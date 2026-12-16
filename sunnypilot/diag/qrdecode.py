"""QR code reader for camera frames: numpy + stdlib only (no OpenCV/zbar on AGNOS).

decode(gray) -> list of payloads (bytes) found in an 8-bit grayscale image (the Y plane
of a camera frame). Steps: local-mean binarization, finder pattern search (1:1:3:1:1 runs,
cross-checked), pick the three finders forming the corner, perspective from the finders and
the bottom-right alignment pattern, optional local correction from every alignment pattern
(wide-angle lens distortion), then format/version info, unmasking, de-interleaving,
Reed-Solomon correction and segment parsing.

Code layout (function patterns, masks, ECC tables, codeword order) mirrors the Nayuki
generator in third_party/qrcode/QrCode.cc that the UI uses to draw codes.
"""
from __future__ import annotations

import itertools
import math
import time

import numpy as np

# --- tables (third_party/qrcode/QrCode.cc) ------------------------------------
# index 0 = LOW, 1 = MEDIUM, 2 = QUARTILE, 3 = HIGH
ECC_CODEWORDS_PER_BLOCK = (
  (-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30,
   30, 30, 30, 30, 30, 30, 30, 30, 30),
  (-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28,
   28, 28, 28, 28, 28, 28, 28, 28, 28),
  (-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30,
   30, 30, 30, 30, 30, 30, 30, 30, 30),
  (-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30,
   30, 30, 30, 30, 30, 30, 30, 30, 30),
)
NUM_ERROR_CORRECTION_BLOCKS = (
  (-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21,
   22, 24, 25),
  (-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38,
   40, 43, 45, 47, 49),
  (-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51,
   53, 56, 59, 62, 65, 68),
  (-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60,
   63, 66, 70, 74, 77, 81),
)
_FORMAT_ECL = {1: 0, 0: 1, 3: 2, 2: 3}  # format-bits value -> table index


class QRError(ValueError):
  pass


class _VersionMismatch(QRError):
  def __init__(self, version):
    super().__init__(f"version info says {version}")
    self.version = version


def _format_table():
  table = []
  for ecl in range(4):
    for mask in range(8):
      data = ecl << 3 | mask
      rem = data
      for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
      table.append(((data << 10 | rem) ^ 0x5412, ecl, mask))
  return table


def _version_table():
  table = []
  for version in range(7, 41):
    rem = version
    for _ in range(12):
      rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    table.append((version << 12 | rem, version))
  return table


FORMAT_TABLE = _format_table()
VERSION_TABLE = _version_table()


def alignment_positions(version: int) -> list[int]:
  if version == 1:
    return []
  num = version // 7 + 2
  step = 26 if version == 32 else (version * 4 + num * 2 + 1) // (num * 2 - 2) * 2
  size = version * 4 + 17
  result = [size - 7 - i * step for i in range(num - 1)][::-1]
  return [6] + result


def num_raw_data_modules(version: int) -> int:
  result = (16 * version + 128) * version + 64
  if version >= 2:
    num = version // 7 + 2
    result -= (25 * num - 10) * num - 55
    if version >= 7:
      result -= 36
  return result


def function_mask(version: int) -> np.ndarray:
  size = version * 4 + 17
  fn = np.zeros((size, size), dtype=bool)  # [y, x]
  fn[6, :] = True
  fn[:, 6] = True
  for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
    fn[max(0, cy - 4):min(size, cy + 5), max(0, cx - 4):min(size, cx + 5)] = True
  pos = alignment_positions(version)
  n = len(pos)
  for i in range(n):
    for j in range(n):
      if not ((i == 0 and j == 0) or (i == 0 and j == n - 1) or (i == n - 1 and j == 0)):
        fn[pos[j] - 2:pos[j] + 3, pos[i] - 2:pos[i] + 3] = True
  fn[0:9, 8] = True   # format copy 1 (x=8 column, y 0..8)
  fn[8, 0:9] = True   # format copy 1 (y=8 row)
  fn[8, size - 8:] = True
  fn[size - 8:, 8] = True
  if version >= 7:
    fn[0:6, size - 11:size - 8] = True
    fn[size - 11:size - 8, 0:6] = True
  return fn


def _mask_pattern(mask: int, size: int) -> np.ndarray:
  y, x = np.mgrid[0:size, 0:size]
  if mask == 0:
    return (x + y) % 2 == 0
  if mask == 1:
    return y % 2 == 0
  if mask == 2:
    return x % 3 == 0
  if mask == 3:
    return (x + y) % 3 == 0
  if mask == 4:
    return (x // 3 + y // 2) % 2 == 0
  if mask == 5:
    return x * y % 2 + x * y % 3 == 0
  if mask == 6:
    return (x * y % 2 + x * y % 3) % 2 == 0
  return ((x + y) % 2 + x * y % 3) % 2 == 0


# --- GF(256) Reed-Solomon (generator 2, primitive 0x11D, first root 2^0) -------
_EXP = [0] * 512
_LOG = [0] * 256
_v = 1
for _i in range(255):
  _EXP[_i] = _v
  _LOG[_v] = _i
  _v <<= 1
  if _v & 0x100:
    _v ^= 0x11D
for _i in range(255, 512):
  _EXP[_i] = _EXP[_i - 255]


def _mul(a, b):
  return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _div(a, b):
  if b == 0:
    raise ZeroDivisionError
  return 0 if a == 0 else _EXP[(_LOG[a] + 255 - _LOG[b]) % 255]


def _pow(x, power):
  return _EXP[(_LOG[x] * power) % 255]


def _inv(x):
  return _EXP[255 - _LOG[x]]


def _poly_scale(p, x):
  return [_mul(c, x) for c in p]


def _poly_add(p, q):
  r = [0] * max(len(p), len(q))
  for i, c in enumerate(p):
    r[i + len(r) - len(p)] = c
  for i, c in enumerate(q):
    r[i + len(r) - len(q)] ^= c
  return r


def _poly_mul(p, q):
  r = [0] * (len(p) + len(q) - 1)
  for j, qc in enumerate(q):
    for i, pc in enumerate(p):
      r[i + j] ^= _mul(pc, qc)
  return r


def _poly_eval(p, x):
  y = p[0]
  for c in p[1:]:
    y = _mul(y, x) ^ c
  return y


def _poly_div(dividend, divisor):
  out = list(dividend)
  for i in range(len(dividend) - (len(divisor) - 1)):
    coef = out[i]
    if coef:
      for j in range(1, len(divisor)):
        if divisor[j]:
          out[i + j] ^= _mul(divisor[j], coef)
  sep = -(len(divisor) - 1)
  return out[:sep], out[sep:]


def rs_correct(msg: list[int], nsym: int) -> list[int]:
  """Corrected codeword (data + ECC), or QRError when beyond nsym/2 errors."""
  synd = [0] + [_poly_eval(msg, _pow(2, i)) for i in range(nsym)]
  if max(synd) == 0:
    return list(msg)
  err_loc, old_loc = [1], [1]
  for i in range(nsym):
    k = i + 1
    delta = synd[k]
    for j in range(1, len(err_loc)):
      delta ^= _mul(err_loc[-(j + 1)], synd[k - j])
    old_loc = old_loc + [0]
    if delta:
      if len(old_loc) > len(err_loc):
        new_loc = _poly_scale(old_loc, delta)
        old_loc = _poly_scale(err_loc, _inv(delta))
        err_loc = new_loc
      err_loc = _poly_add(err_loc, _poly_scale(old_loc, delta))
  while err_loc and err_loc[0] == 0:
    err_loc.pop(0)
  errs = len(err_loc) - 1
  if errs * 2 > nsym:
    raise QRError("too many errors")
  rev = err_loc[::-1]
  n = len(msg)
  err_pos = [n - 1 - i for i in range(n) if _poly_eval(rev, _pow(2, i)) == 0]
  if len(err_pos) != errs:
    raise QRError("error locator mismatch")
  coef_pos = [n - 1 - p for p in err_pos]
  e_loc = [1]
  for i in coef_pos:
    e_loc = _poly_mul(e_loc, _poly_add([1], [_pow(2, i), 0]))
  _, err_eval = _poly_div(_poly_mul(synd[::-1], e_loc), [1] + [0] * len(e_loc))
  err_eval = err_eval[::-1]
  xs = [_pow(2, p) for p in coef_pos]  # error locators X_i = 2^(coefficient power)
  out = list(msg)
  for i, xi in enumerate(xs):
    xi_inv = _inv(xi)
    prime = 1
    for j, xj in enumerate(xs):
      if j != i:
        prime = _mul(prime, 1 ^ _mul(xi_inv, xj))
    if prime == 0:
      raise QRError("Forney failed")
    y = _mul(xi, _poly_eval(err_eval[::-1], xi_inv))
    out[err_pos[i]] ^= _div(y, prime)
  if max(_poly_eval(out, _pow(2, i)) for i in range(nsym)) != 0:
    raise QRError("correction failed")
  return out


# --- grid -> payload -----------------------------------------------------------

def _hamming(a, b):
  return bin(a ^ b).count("1")


def _read_format(grid):
  size = grid.shape[0]
  bit = lambda x, y: int(grid[y, x])  # noqa: E731
  c1 = 0
  for i in range(6):
    c1 |= bit(8, i) << i
  c1 |= bit(8, 7) << 6 | bit(8, 8) << 7 | bit(7, 8) << 8
  for i in range(9, 15):
    c1 |= bit(14 - i, 8) << i
  c2 = 0
  for i in range(8):
    c2 |= bit(size - 1 - i, 8) << i
  for i in range(8, 15):
    c2 |= bit(8, size - 15 + i) << i
  best = min(((min(_hamming(c1, word), _hamming(c2, word)), ecl, mask) for word, ecl, mask in FORMAT_TABLE))
  if best[0] > 3:
    raise QRError("format info unreadable")
  return _FORMAT_ECL[best[1]], best[2]


def read_version_info(grid) -> int | None:
  size = grid.shape[0]
  if size < 45:
    return None
  v1 = v2 = 0
  for i in range(18):
    a, b = size - 11 + i % 3, i // 3
    v1 |= int(grid[b, a]) << i
    v2 |= int(grid[a, b]) << i
  dist, version = min((min(_hamming(v1, word), _hamming(v2, word)), version) for word, version in VERSION_TABLE)
  return version if dist <= 3 else None


def decode_grid(grid: np.ndarray) -> bytes:
  """Module matrix [y, x] (True = dark) -> payload bytes."""
  size = grid.shape[0]
  if grid.shape != (size, size) or size < 21 or (size - 17) % 4:
    raise QRError("bad grid size")
  version = (size - 17) // 4
  if version >= 7:
    stated = read_version_info(grid)
    if stated is not None and stated != version:
      raise _VersionMismatch(stated)
  ecl, mask = _read_format(grid)
  fn = function_mask(version)
  data = grid ^ (_mask_pattern(mask, size) & ~fn)
  bits = []
  right = size - 1
  while right >= 1:
    if right == 6:
      right = 5
    upward = ((right + 1) & 2) == 0
    for vert in range(size):
      y = size - 1 - vert if upward else vert
      for j in range(2):
        x = right - j
        if not fn[y, x]:
          bits.append(int(data[y, x]))
    right -= 2
  raw_count = num_raw_data_modules(version) // 8
  codewords = [int("".join(map(str, bits[i * 8:i * 8 + 8])), 2) for i in range(raw_count)]
  num_blocks = NUM_ERROR_CORRECTION_BLOCKS[ecl][version]
  ecc_len = ECC_CODEWORDS_PER_BLOCK[ecl][version]
  num_short = num_blocks - raw_count % num_blocks
  short_len = raw_count // num_blocks
  blocks = [[] for _ in range(num_blocks)]
  k = 0
  for i in range(short_len + 1):
    for j in range(num_blocks):
      if i == short_len - ecc_len and j < num_short:  # padding byte of short blocks
        continue
      blocks[j].append(codewords[k])
      k += 1
  payload = []
  for block in blocks:
    fixed = rs_correct(block, ecc_len)
    payload.extend(fixed[:len(block) - ecc_len])
  return _parse_segments(payload, version)


def _parse_segments(codewords, version):
  bits = "".join(f"{c:08b}" for c in codewords)
  pos = 0
  out = bytearray()
  group = 0 if version <= 9 else (1 if version <= 26 else 2)
  alnum = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"

  def take(n):
    nonlocal pos
    if pos + n > len(bits):
      raise QRError("truncated segment")
    value = int(bits[pos:pos + n], 2)
    pos += n
    return value

  while len(bits) - pos >= 4:
    mode = take(4)
    if mode == 0:
      break
    if mode == 4:  # byte
      count = take((8, 16, 16)[group])
      out += bytes(take(8) for _ in range(count))
    elif mode == 1:  # numeric
      count = take((10, 12, 14)[group])
      digits = ""
      while count >= 3:
        digits += f"{take(10):03d}"
        count -= 3
      if count == 2:
        digits += f"{take(7):02d}"
      elif count == 1:
        digits += f"{take(4):01d}"
      out += digits.encode()
    elif mode == 2:  # alphanumeric
      count = take((9, 11, 13)[group])
      text = ""
      while count >= 2:
        value = take(11)
        text += alnum[value // 45] + alnum[value % 45]
        count -= 2
      if count:
        text += alnum[take(6)]
      out += text.encode()
    elif mode == 7:  # ECI designator: ignored (payload is taken as bytes)
      first = take(8)
      if first & 0x80:
        take(8 if first & 0x40 == 0 else 16)
    else:
      raise QRError(f"unsupported segment mode {mode}")
  return bytes(out)


# --- image -> grid ---------------------------------------------------------------

def _box_mean(gray: np.ndarray, radius: int) -> np.ndarray:
  h, w = gray.shape
  integral = np.zeros((h + 1, w + 1), dtype=np.float64)
  integral[1:, 1:] = gray.cumsum(0, dtype=np.float64).cumsum(1)
  ys = np.arange(h)
  xs = np.arange(w)
  y0, y1 = np.clip(ys - radius, 0, h), np.clip(ys + radius + 1, 0, h)
  x0, x1 = np.clip(xs - radius, 0, w), np.clip(xs + radius + 1, 0, w)
  total = integral[y1][:, x1] - integral[y0][:, x1] - integral[y1][:, x0] + integral[y0][:, x0]
  area = (y1 - y0)[:, None] * (x1 - x0)[None, :]
  return (total / area).astype(np.float32)


def _otsu(gray: np.ndarray) -> float:
  hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
  total = hist.sum()
  omega = np.cumsum(hist) / total
  mu = np.cumsum(hist * np.arange(256)) / total
  denom = omega * (1 - omega)
  denom[denom == 0] = np.nan
  sigma = (mu[-1] * omega - mu) ** 2 / denom
  if np.all(np.isnan(sigma)):  # flat image
    return 128.0
  return float(np.nanargmax(sigma))


class _Image:
  def __init__(self, gray: np.ndarray, mean: np.ndarray, delta: np.ndarray | float):
    self.gray = gray.astype(np.float32)
    self.h, self.w = gray.shape
    self.mean = mean
    padded = np.pad(self.gray, 1, mode="edge")
    # 3x3 mean for run detection: sensor noise would otherwise speckle flat areas with false runs
    box = sum(padded[dy:dy + self.h, dx:dx + self.w] for dy in range(3) for dx in range(3)) / 9.0
    self.black = box < mean - delta
    # light [1,2,1] smoothing for module sampling (keeps small modules sharp)
    rows = (padded[:, :-2] + 2 * padded[:, 1:-1] + padded[:, 2:]) / 4.0
    self.fine = (rows[:-2] + 2 * rows[1:-1] + rows[2:]) / 4.0

  def sample(self, pts: np.ndarray) -> np.ndarray:
    """Dark/light at sub-pixel points (bilinear), decided against the local mean."""
    x = np.clip(pts[..., 0], 0, self.w - 1.001)
    y = np.clip(pts[..., 1], 0, self.h - 1.001)
    x0, y0 = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = x - x0, y - y0
    f = self.fine
    value = ((f[y0, x0] * (1 - fx) + f[y0, x0 + 1] * fx) * (1 - fy) + (f[y0 + 1, x0] * (1 - fx) + f[y0 + 1, x0 + 1] * fx) * fy)
    return value < self.mean[y0, x0]


class Lens:
  """Equidistant fisheye (r = f * theta) around (cx, cy): the comma driver camera model."""

  def __init__(self, focal: float, cx: float, cy: float):
    self.focal, self.center = float(focal), np.array([cx, cy], dtype=np.float64)

  def _remap(self, pts, fn):
    pts = np.asarray(pts, dtype=np.float64)
    d = pts - self.center
    r = np.sqrt((d ** 2).sum(-1, keepdims=True))
    safe = np.maximum(r, 1e-9)
    return self.center + d * np.where(r > 1e-9, fn(safe) / safe, 1.0)

  def to_ideal(self, pts):
    """Frame pixel -> pinhole (rectified) pixel."""
    return self._remap(pts, lambda r: self.focal * np.tan(np.minimum(r / self.focal, 1.4)))

  def to_frame(self, pts):
    """Pinhole (rectified) pixel -> frame pixel."""
    return self._remap(pts, lambda r: self.focal * np.arctan(r / self.focal))


# common/transformations/camera.py: driver camera = fisheye with f=567 at 1928x1208 (AR0231/OX03C10)
# and 567*3/4 at 1344x760 (OS04C10). The value is approximate, so decoding also tries without it.
_DRIVER_FOCAL = {(1928, 1208): 567.0, (1344, 760): 567.0 / 4 * 3, (964, 604): 567.0 / 2}  # + half-resolution scan


def driver_camera_lens(width: int, height: int) -> Lens | None:
  focal = _DRIVER_FOCAL.get((width, height))
  return Lens(focal, width / 2.0, height / 2.0) if focal else None


class _View:
  """Sampling in rectified coordinates (or frame coordinates when lens is None)."""

  def __init__(self, img: _Image, lens: Lens | None):
    self.img, self.lens = img, lens

  def sample(self, pts):
    return self.img.sample(self.lens.to_frame(pts) if self.lens else np.asarray(pts, dtype=np.float64))

  def finders(self, found):
    if self.lens is None:
      return found
    out = []
    for x, y, module, hits in found:
      c = self.lens.to_ideal([x, y])
      mx = np.linalg.norm(self.lens.to_ideal([x + module, y]) - c)
      my = np.linalg.norm(self.lens.to_ideal([x, y + module]) - c)
      out.append([float(c[0]), float(c[1]), float((mx + my) / 2), hits])
    return out


def _ratio_ok(counts, tol=0.7):
  total = sum(counts)
  if total < 7:
    return False
  m = total / 7.0
  limit = m * tol
  return (abs(counts[0] - m) < limit and abs(counts[1] - m) < limit and abs(counts[2] - 3 * m) < 3 * limit
          and abs(counts[3] - m) < limit and abs(counts[4] - m) < limit)


def _cross_check(line: np.ndarray, p: int, limit: int):
  n = len(line)
  if p < 0 or p >= n or not line[p]:
    return None
  c = [0, 0, 0, 0, 0]
  i = p
  while i >= 0 and line[i] and c[2] <= limit:
    c[2] += 1
    i -= 1
  while i >= 0 and not line[i] and c[1] <= limit:
    c[1] += 1
    i -= 1
  while i >= 0 and line[i] and c[0] <= limit:
    c[0] += 1
    i -= 1
  j = p + 1
  while j < n and line[j] and c[2] <= limit * 3:
    c[2] += 1
    j += 1
  while j < n and not line[j] and c[3] <= limit:
    c[3] += 1
    j += 1
  while j < n and line[j] and c[4] <= limit:
    c[4] += 1
    j += 1
  if min(c) == 0 or not _ratio_ok(c):
    return None
  center = (j - c[4] - c[3]) - c[2] / 2.0
  return center, sum(c)


def find_finders(img: _Image, row_step: int = 2):
  """Candidate finder centers: list of [x, y, module_size, hits]."""
  black = img.black
  found: list[list[float]] = []
  for y in range(0, img.h, row_step):
    row = black[y]
    change = np.flatnonzero(row[1:] != row[:-1]) + 1
    if len(change) < 5:
      continue
    starts = np.concatenate(([0], change))
    lens = np.diff(np.concatenate((starts, [img.w])))
    colors = row[starts]
    win = np.lib.stride_tricks.sliding_window_view(lens, 5).astype(np.float32)
    m = win.sum(1) / 7.0
    tol = 0.7 * m
    ok = (colors[:-4] & (np.abs(win[:, 0] - m) < tol) & (np.abs(win[:, 1] - m) < tol) & (np.abs(win[:, 2] - 3 * m) < 3 * tol)
          & (np.abs(win[:, 3] - m) < tol) & (np.abs(win[:, 4] - m) < tol) & (m >= 1.2))
    for i in np.flatnonzero(ok):
      cx = starts[i + 2] + lens[i + 2] / 2.0
      module = float(m[i])
      limit = int(module * 4) + 2
      vert = _cross_check(black[:, int(cx)], y, limit)
      if vert is None:
        continue
      cy, vtotal = vert
      horiz = _cross_check(black[int(cy)], int(cx), limit)
      if horiz is None:
        continue
      cx, htotal = horiz
      if not 0.6 < vtotal / htotal < 1.6:
        continue
      module = (vtotal + htotal) / 14.0
      for cand in found:
        if abs(cand[0] - cx) < module * 2 and abs(cand[1] - cy) < module * 2 and 0.6 < cand[2] / module < 1.6:
          hits = cand[3]
          cand[0] = (cand[0] * hits + cx) / (hits + 1)
          cand[1] = (cand[1] * hits + cy) / (hits + 1)
          cand[2] = (cand[2] * hits + module) / (hits + 1)
          cand[3] = hits + 1
          break
      else:
        found.append([cx, cy, module, 1])
  return found


def _triples(found, limit=4):
  cands = sorted(found, key=lambda c: -c[3])[:10]
  if sum(1 for c in cands if c[3] >= 2) >= 3:
    cands = [c for c in cands if c[3] >= 2]
  scored = []
  for a, b, c in itertools.combinations(cands, 3):
    sizes = (a[2], b[2], c[2])
    if max(sizes) / min(sizes) > 1.6:
      continue
    pts = [np.array(p[:2]) for p in (a, b, c)]
    d = [np.linalg.norm(pts[1] - pts[2]), np.linalg.norm(pts[0] - pts[2]), np.linalg.norm(pts[0] - pts[1])]
    corner = int(np.argmax(d))  # vertex opposite the longest side = top-left
    others = [i for i in range(3) if i != corner]
    s1, s2 = d[others[0]], d[others[1]]
    module = sum(sizes) / 3
    if min(s1, s2) < 10 * module or not 0.6 < s1 / s2 < 1.66:
      continue
    hyp = math.hypot(s1, s2)
    if not 0.85 < d[corner] / hyp < 1.15:
      continue
    score = abs(s1 - s2) / max(s1, s2) + abs(d[corner] - hyp) / hyp + (max(sizes) - min(sizes)) / module * 0.3
    tl, p, q = pts[corner], pts[others[0]], pts[others[1]]
    cross = (p[0] - tl[0]) * (q[1] - tl[1]) - (p[1] - tl[1]) * (q[0] - tl[0])
    tr, bl = (p, q) if cross > 0 else (q, p)
    s_tr = sizes[others[0] if cross > 0 else others[1]]
    s_bl = sizes[others[1] if cross > 0 else others[0]]
    scored.append((score, tl, tr, bl, (sizes[corner], s_tr, s_bl)))
  scored.sort(key=lambda s: s[0])
  return scored[:limit]


def _homography(src, dst):
  a, b = [], []
  for (u, v), (x, y) in zip(src, dst, strict=True):
    a.append([u, v, 1, 0, 0, 0, -u * x, -v * x])
    b.append(x)
    a.append([0, 0, 0, u, v, 1, -u * y, -v * y])
    b.append(y)
  h = np.linalg.solve(np.array(a, dtype=np.float64), np.array(b, dtype=np.float64))
  return np.append(h, 1.0).reshape(3, 3)


def _apply(hmat, uv):
  uv = np.asarray(uv, dtype=np.float64)
  ones = np.ones(uv.shape[:-1] + (1,))
  p = np.concatenate([uv, ones], axis=-1) @ hmat.T
  return p[..., :2] / p[..., 2:3]


_ALIGN_TEMPLATE = np.array([[max(abs(dx), abs(dy)) != 1 for dx in range(-2, 3)] for dy in range(-2, 3)])
_ALIGN_OFFSETS = np.array([(dx, dy) for dy in range(-2, 3) for dx in range(-2, 3)], dtype=np.float64)


def _find_alignment(img: _Image, center, ex, ey, radius_modules=4.0, min_agree=22):
  """Best alignment-pattern center near `center` (pixels); ex/ey = one module along x/y."""
  module = (np.linalg.norm(ex) + np.linalg.norm(ey)) / 2
  r = max(2, int(radius_modules * module))
  step = max(1, int(module / 3))
  gx, gy = np.meshgrid(np.arange(-r, r + 1, step), np.arange(-r, r + 1, step))
  cands = np.stack([gx.ravel() + center[0], gy.ravel() + center[1]], axis=1)
  offs = _ALIGN_OFFSETS[:, :1] * ex + _ALIGN_OFFSETS[:, 1:] * ey
  pts = cands[:, None, :] + offs[None, :, :]
  agree = (img.sample(pts) == _ALIGN_TEMPLATE.ravel()[None, :]).sum(1)
  best = int(np.argmax(agree - np.hypot(gx.ravel(), gy.ravel()) / (r * 4.0)))
  if agree[best] < min_agree:
    return None
  return cands[best]


def _sample_grid(img: _Image, hmat, size, correction=None):
  v, u = np.mgrid[0:size, 0:size]
  uv = np.stack([u + 0.5, v + 0.5], axis=-1).astype(np.float64)
  pts = _apply(hmat, uv)
  if correction is not None:
    pts = pts + correction(uv)
  return img.sample(pts)


def _correction_field(refs_uv, deltas):
  refs_uv = np.asarray(refs_uv, dtype=np.float64)
  deltas = np.asarray(deltas, dtype=np.float64)

  def field(uv):
    d2 = ((uv[..., None, :] - refs_uv) ** 2).sum(-1) + 1.0
    w = 1.0 / d2 ** 1.5
    return (w[..., None] * deltas).sum(-2) / w.sum(-1)[..., None]
  return field


def _perspective_guess(tl, tr, bl, sizes, t):
  """Point (t, t) of the finder frame (tl=(0,0), tr=(1,0), bl=(0,1)) under the perspective
  implied by the finder sizes: apparent size ~ 1/w with w = 1 + a*u + b*v."""
  s_tl, s_tr, s_bl = sizes
  a, b = s_tl / s_tr - 1.0, s_tl / s_bl - 1.0
  if not (-0.6 < a < 1.5 and -0.6 < b < 1.5):
    return None
  axis_u, axis_v = tr * (1 + a) - tl, bl * (1 + b) - tl
  w = 1 + (a + b) * t
  return (tl + (axis_u + axis_v) * t) / w if w > 0.2 else None


def _try_size(img: _Image, tl, tr, bl, size, finder_sizes=None):
  version = (size - 17) // 4
  d = size - 7.0
  ex, ey = (tr - tl) / d, (bl - tl) / d
  src = [(3.5, 3.5), (size - 3.5, 3.5), (3.5, size - 3.5)]
  dst = [tl, tr, bl]
  if version >= 2:
    t = (size - 10.0) / d  # alignment center (size-6.5) in finder-frame units
    affine = tl + ex * (size - 10.0) + ey * (size - 10.0)
    guesses = [affine]
    if finder_sizes is not None:
      persp = _perspective_guess(tl, tr, bl, finder_sizes, t)
      if persp is not None and np.linalg.norm(persp - affine) > np.linalg.norm(ex):
        guesses.insert(0, persp)
    found = None
    # Perspective moves it several modules off the affine guess; farther = stricter match.
    for radius, agree in ((4.0, 22), (8.0, 23), (12.0, 24), (16.0, 24)):
      for guess in guesses:
        scale = 1.0
        if finder_sizes is not None and guess is not affine:
          s_tl, s_tr, s_bl = finder_sizes
          scale = (s_tl / (1 + (s_tl / s_tr + s_tl / s_bl - 2) * t)) / (sum(finder_sizes) / 3)  # module size there
        found = _find_alignment(img, guess, ex * scale, ey * scale, radius_modules=radius, min_agree=agree)
        if found is not None:
          break
      if found is not None:
        break
    br_uv = (size - 6.5, size - 6.5)
    br = found if found is not None else guesses[0]
  else:
    br_uv, br = (size - 3.5, size - 3.5), tr + bl - tl
  hmat = _homography(src + [br_uv], dst + [br])
  grids = [_sample_grid(img, hmat, size)]
  if version >= 2:
    mesh = _alignment_mesh(img, hmat, version, src, dst)
    if mesh is not None:
      grids.append(_sample_mesh(img, hmat, mesh, size))
  return grids


def _alignment_mesh(img: _Image, hmat, version, finder_uv, finder_px):
  """Pixel position of every alignment-grid node, found near the homography prediction.

  Wide-angle lenses bend large codes; one homography then drifts by a module or more
  between the finders. Nodes are located from the nearest already-placed neighbours
  outward, so the prediction for each step already includes the local distortion.
  """
  pos = alignment_positions(version)
  n = len(pos)
  nodes = np.full((n, n, 2), np.nan)
  known_uv, known_delta = [tuple(p) for p in finder_uv], [np.asarray(p) - _apply(hmat, uv) for uv, p in zip(finder_uv, finder_px,
                                                                                                         strict=True)]
  corners = {(0, 0), (n - 1, 0), (0, n - 1)}
  order = sorted(((i, j) for i in range(n) for j in range(n)), key=lambda ij: ij[0] + ij[1])
  found = 0
  for i, j in order:
    uv = np.array([pos[i] + 0.5, pos[j] + 0.5])
    field = _correction_field(known_uv, known_delta)
    pred = _apply(hmat, uv) + field(uv)
    if (i, j) in corners:
      nodes[j, i] = pred
      continue
    lex = _apply(hmat, uv + [1, 0]) - _apply(hmat, uv)
    ley = _apply(hmat, uv + [0, 1]) - _apply(hmat, uv)
    hit = _find_alignment(img, pred, lex, ley, radius_modules=3.0, min_agree=23)
    if hit is not None:
      found += 1
      known_uv.append(tuple(uv))
      known_delta.append(hit - _apply(hmat, uv))
      nodes[j, i] = hit
    else:
      nodes[j, i] = pred
  return (np.array(pos, dtype=np.float64) + 0.5, nodes) if found else None


def _sample_mesh(img: _Image, hmat, mesh, size):
  """Homography plus the lens residual, interpolated bilinearly between alignment-grid nodes.

  Interpolating positions directly would drop the perspective inside each (up to 28-module)
  cell; the residual (node - homography) is smooth, so it interpolates well.
  """
  node_uv, nodes = mesh
  n = len(node_uv)
  nu, nv = np.meshgrid(node_uv, node_uv)
  residual = nodes - _apply(hmat, np.stack([nu, nv], axis=-1))
  v, u = np.mgrid[0:size, 0:size]
  u, v = u + 0.5, v + 0.5
  i = np.clip(np.searchsorted(node_uv, u) - 1, 0, n - 2)
  j = np.clip(np.searchsorted(node_uv, v) - 1, 0, n - 2)
  t = np.clip((u - node_uv[i]) / (node_uv[i + 1] - node_uv[i]), -0.5, 1.5)[..., None]
  s = np.clip((v - node_uv[j]) / (node_uv[j + 1] - node_uv[j]), -0.5, 1.5)[..., None]
  delta = (residual[j, i] * (1 - t) * (1 - s) + residual[j, i + 1] * t * (1 - s) + residual[j + 1, i] * (1 - t) * s
           + residual[j + 1, i + 1] * t * s)
  return img.sample(_apply(hmat, np.stack([u, v], axis=-1)) + delta)


_TIMING_STEPS = 3  # samples per module along a timing line


def _run_regularity(samples: np.ndarray, modules: int) -> float:
  """Share of runs one module long (2..4 samples), 0 when the run count is far from `modules`."""
  change = np.flatnonzero(samples[1:] != samples[:-1]) + 1
  runs = np.diff(np.concatenate(([0], change, [len(samples)])))[1:-1]  # edge runs are clipped
  if not 0.75 * modules <= len(runs) + 2 <= 1.25 * modules:
    return 0.0
  return float(((runs >= 2) & (runs <= 4)).mean()) if len(runs) else 0.0


def _timing_score(img: _Image, tl, tr, bl, size) -> float:
  """How much row and column 6 look like the alternating timing pattern.

  Checks run lengths rather than phase: along a tilted edge the module spacing is not uniform
  and the finder-only frame drifts by up to half a module, but every run of the timing pattern
  stays about one module long. Data areas and false finder triples fail this. Cheap enough to
  reject candidates before the full alignment search.
  """
  hmat = _homography([(3.5, 3.5), (size - 3.5, 3.5), (3.5, size - 3.5), (size - 3.5, size - 3.5)], [tl, tr, bl, tr + bl - tl])
  modules = size - 16
  t = 8 + (np.arange(modules * _TIMING_STEPS, dtype=np.float64) + 0.5) / _TIMING_STEPS
  best_row = best_col = 0.0
  for offset in (0.0, -0.5, 0.5, -1.0, 1.0):  # lens residue can shift the line sideways by up to a module
    across = np.full_like(t, 6.5 + offset)
    if best_row < TIMING_MIN:
      best_row = max(best_row, _run_regularity(img.sample(_apply(hmat, np.stack([t, across], axis=-1))), modules))
    if best_col < TIMING_MIN:
      best_col = max(best_col, _run_regularity(img.sample(_apply(hmat, np.stack([across, t], axis=-1))), modules))
  return min(best_row, best_col)


TIMING_MIN = 0.7


class _Deadline:
  def __init__(self, seconds):
    self.until = None if seconds is None else time.monotonic() + seconds

  def passed(self):
    return self.until is not None and time.monotonic() > self.until


def _decode_triple(img: _Image, tl, tr, bl, finder_sizes, deadline: _Deadline):
  s_tl, s_tr, s_bl = finder_sizes
  # geometric mean of the end sizes: module size changes along a tilted edge
  est = (np.linalg.norm(tr - tl) / math.sqrt(s_tl * s_tr) + np.linalg.norm(bl - tl) / math.sqrt(s_tl * s_bl)) / 2 + 7
  size = int(round(est))
  size += {0: 1, 1: 0, 2: -1, 3: 2}[size % 4]
  sizes = [s for s in (size, size - 4, size + 4, size - 8, size + 8, size - 12, size + 12) if 21 <= s <= 177]
  # Reject false finder triples cheaply: a real code shows timing lines for some nearby size.
  # (Not a size selector: lens residue lowers the score of the right size as well.)
  if not sizes or max(_timing_score(img, tl, tr, bl, s) for s in sizes) < TIMING_MIN:
    return None
  tried = set()
  while sizes and not deadline.passed():
    size = sizes.pop(0)
    if size in tried:
      continue
    tried.add(size)
    for grid in _try_size(img, tl, tr, bl, size, finder_sizes):
      for candidate in (grid, grid.T):  # .T: mirrored image
        try:
          return decode_grid(candidate)
        except _VersionMismatch as mismatch:
          sizes.insert(0, mismatch.version * 4 + 17)
        except QRError:
          continue
  return None


def decode(gray: np.ndarray, max_attempts: int = 3, lenses: tuple[Lens | None, ...] = (None,),
           time_budget: float | None = None) -> list[bytes]:
  """Payloads of QR codes found in a grayscale image (usually zero or one).

  lenses: camera models to try in order (None = treat the frame as a pinhole image).
  time_budget: stop searching after this many seconds (camera scanning just takes the next frame).
  """
  deadline = _Deadline(time_budget)
  gray = np.ascontiguousarray(gray, dtype=np.uint8)
  if gray.ndim != 2 or min(gray.shape) < 21:
    return []
  h, w = gray.shape
  # Local mean over a few modules: a wide window would mix in the dark car interior around
  # the phone and push the threshold below the white gaps of the finder patterns.
  def local(div):
    mean = _box_mean(gray.astype(np.float32), max(6, min(h, w) // div))
    return mean, np.maximum(5.0, mean * 0.08)

  attempts = [lambda: local(60), lambda: local(30),
              lambda: (np.full(gray.shape, _otsu(gray), dtype=np.float32), 0.0)]
  for attempt in attempts[:max_attempts]:
    if deadline.passed():
      break
    img = _Image(gray, *attempt())
    found = find_finders(img)
    if len(found) < 3:
      continue
    for lens in lenses:
      view = _View(img, lens)
      for _, tl, tr, bl, finder_sizes in _triples(view.finders(found)):
        if deadline.passed():
          return []
        payload = _decode_triple(view, tl, tr, bl, finder_sizes, deadline)
        if payload is not None:
          return [payload]
  return []
