"""Synthetic driver-camera frames with a QR code on a phone screen (tests only).

Renders a module matrix into a 1928x1208 grayscale frame (comma 3 driver camera size)
through a perspective tilt, radial (wide-angle) distortion, defocus blur and sensor noise.
"""
from __future__ import annotations

import numpy as np

FRAME_W, FRAME_H = 1928, 1208


def qr_matrix(payload: bytes, error="M", version=None) -> np.ndarray:
  import qrcode
  from qrcode.constants import ERROR_CORRECT_H, ERROR_CORRECT_L, ERROR_CORRECT_M, ERROR_CORRECT_Q
  level = {"L": ERROR_CORRECT_L, "M": ERROR_CORRECT_M, "Q": ERROR_CORRECT_Q, "H": ERROR_CORRECT_H}[error]
  qr = qrcode.QRCode(version=version, error_correction=level, border=0)
  qr.add_data(payload, optimize=0)
  qr.make(fit=version is None)
  return np.array(qr.get_matrix(), dtype=bool)


def _blur(img: np.ndarray, sigma: float) -> np.ndarray:
  if sigma <= 0:
    return img
  radius = max(1, int(sigma * 3))
  x = np.arange(-radius, radius + 1)
  kernel = np.exp(-x ** 2 / (2 * sigma ** 2))
  kernel /= kernel.sum()
  out = np.apply_along_axis(lambda r: np.convolve(r, kernel, mode="same"), 1, img)
  return np.apply_along_axis(lambda c: np.convolve(c, kernel, mode="same"), 0, out)


DRIVER_FOCAL = 567.0  # common/transformations/camera.py, comma 3 driver camera (equidistant fisheye)


def render(matrix: np.ndarray, *, center=(964, 604), module_px=4.0, rotate_deg=8.0, tilt=0.15, distortion=0.0,
           fisheye_focal: float | None = DRIVER_FOCAL, blur=1.0, noise=6.0, dark=35.0, light=210.0, background=70.0,
           mirror=False, glare=0.0, seed=0) -> np.ndarray:
  """center / module_px are in rectified (pinhole) pixels when fisheye_focal is set."""
  rng = np.random.default_rng(seed)
  size = matrix.shape[0]
  quiet = 4
  total = size + 2 * quiet
  ys, xs = np.mgrid[0:FRAME_H, 0:FRAME_W].astype(np.float64)
  cx, cy = FRAME_W / 2, FRAME_H / 2
  dx, dy = xs - cx, ys - cy
  r = np.hypot(dx, dy)
  if fisheye_focal:
    # frame pixel (r = f*theta) -> rectified pinhole pixel (r = f*tan(theta))
    scale = np.where(r > 1e-9, fisheye_focal * np.tan(np.minimum(r / fisheye_focal, 1.4)) / np.maximum(r, 1e-9), 1.0)
  else:
    scale = 1.0
  # extra radial term on top (lens model mismatch)
  scale = scale * (1 + distortion * (r / (FRAME_W / 2)) ** 2)
  ux, uy = cx + dx * scale, cy + dy * scale
  # ideal pixel -> code plane (modules): inverse of rotation + scale + perspective tilt
  a = np.deg2rad(rotate_deg)
  px, py = ux - center[0], uy - center[1]
  w = 1.0 / (1.0 - tilt * py / (total * module_px))  # projective tilt (top edge farther than bottom)
  px, py = px * w, py * w
  u = (np.cos(a) * px + np.sin(a) * py) / module_px + total / 2
  v = (-np.sin(a) * px + np.cos(a) * py) / module_px + total / 2
  if mirror:
    u = total - u
  inside = (u >= 0) & (u < total) & (v >= 0) & (v < total)
  mu, mv = np.floor(u).astype(int) - quiet, np.floor(v).astype(int) - quiet
  on_code = inside & (mu >= 0) & (mu < size) & (mv >= 0) & (mv < size)
  frame = np.full((FRAME_H, FRAME_W), background, dtype=np.float64)
  frame[inside] = light
  dark_px = np.zeros_like(on_code)
  dark_px[on_code] = matrix[mv[on_code], mu[on_code]]
  frame[dark_px] = dark
  if glare:
    frame += glare * np.exp(-((xs - center[0] - 60) ** 2 + (ys - center[1] + 40) ** 2) / (2 * (total * module_px / 3) ** 2))
  frame = _blur(frame, blur)
  frame += rng.normal(0, noise, frame.shape)
  return np.clip(frame, 0, 255).astype(np.uint8)
