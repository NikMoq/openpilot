"""ARM emulation: what the stock ACC radar sees on bus 2 with openpilot longitudinal (safety param 1).

The radar must stay in ACC standby: no driver buttons, no engine/brake "ACC active" status. Everything else, the
car bus, the stock mode (param 0) and the radar's emergency braking frame must be untouched.
Usage: python long_radar_emulation.py <signed or unsigned image>
"""
import hashlib
import sys
from pathlib import Path

from raw_image import RawExactImage, native


def xored(d):
  s = 0
  for c in d[1:]:
    s ^= c
  return bytes([s]) + bytes(d[1:])


def forwarded(image, addr, bus, raw):
  """Payloads sent to the other side of the harness, with their packet checksum verified."""
  q, _ = image.rx(addr, bus, raw)
  out = []
  for dest, packets in q.items():
    for p in packets:
      if int.from_bytes(p[1:5], "little") >> 3 != addr:
        continue
      n, s = p[0] >> 4, 0
      for c in p[:6 + n]:
        s ^= c
      assert s == 0, "packet checksum"
      out.append((int(dest), p[6:6 + n]))
  return out


def main(path):
  raw = Path(path).read_bytes()
  image = RawExactImage(path, hashlib.sha256(raw).hexdigest())
  res = {}
  gra = {n: native(3, 1 << b) for n, b in {"SET": 16, "RES": 17, "UP": 11, "DOWN": 10, "UP long": 13, "DOWN long": 12, "tip up": 25, "tip down": 24}.items()}
  idle, cancel, off = native(3), native(3, 1 << 9), xored((int.from_bytes(native(3), "little") & ~(1 << 8)).to_bytes(4, "little"))
  gap = native(3, 1 << 26)
  def mo2(s):
    return bytes([0x11, 0x22, (s << 6) | 0x3, 0x44, 0x55, 0x66, 0x77, 0x88])
  def mo3(b):
    return bytes([1, 2, 3, 4, (b << 5) | 0x12, 6, 7, 8])
  def br8(acc):
    return xored([0, 0x05 | (acc << 4), 0x7F, 0x7F, 0x10, (acc << 7) | 0x21, 0xE8, 0x01])
  def awv(**k):
    return xored([0, 5, k.get("b2", 0), 0, k.get("b4", 0), 0, 0x80 | k.get("b6", 0), 0xD0])
  masked = [(a, d) for a, d in [(0x38A, x) for x in gra.values()] + [(0x288, mo2(1)), (0x288, mo2(2)), (0x380, mo3(0)), (0x1AC, br8(1))]]
  plain = [(0x38A, idle), (0x38A, cancel), (0x38A, off), (0x38A, gap), (0x288, mo2(0)), (0x288, mo2(3)), (0x380, mo3(1)), (0x1AC, br8(0)),
           (0x1A0, bytes(range(8))), (0x480, bytes(range(8))), (0x5A0, bytes(range(8)))]

  for param in (0, 1):
    assert image.call("set_safety_hooks", 21, param) == 0
    for allowed in (0, 1):
      image.cpu.mem_write(image.symbols["controls_allowed"], bytes([allowed]))
      res[f"param {param}, controls {allowed}: ordinary frames reach the radar unchanged"] = all(forwarded(image, a, 0, d) == [(2, d)] for a, d in plain)
    if param == 0:
      res["stock mode: buttons and ACC status reach the radar unchanged"] = all(forwarded(image, a, 0, d) == [(2, d)] for a, d in masked)
  for name, d in gra.items():
    res[f"long mode: {name} hidden, frame valid"] = forwarded(image, 0x38A, 0, d) == [(2, idle)]
  res["long mode: engine cruise 1/2 shown as standby"] = all(forwarded(image, 0x288, 0, mo2(s)) == [(2, mo2(0))] for s in (1, 2))
  res["long mode: Motor_3 bit 37 as without ACC"] = forwarded(image, 0x380, 0, mo3(0)) == [(2, mo3(1))]
  res["long mode: brake ACC status hidden, checksum valid"] = forwarded(image, 0x1AC, 0, br8(1)) == [(2, br8(0))]
  bad = bytes([br8(1)[0] ^ 1]) + br8(1)[1:]
  res["long mode: a broken brake frame is not repaired"] = forwarded(image, 0x1AC, 0, bad) == [(2, bad)]
  badg = bytes([gra["SET"][0] ^ 1]) + gra["SET"][1:]
  res["long mode: a broken button frame is not repaired"] = forwarded(image, 0x38A, 0, badg) == [(2, badg)]
  for name, k in {"prefill": {"b2": 2}, "partial braking": {"b2": 0x80}, "hold": {"b2": 0x40}, "warning": {"b4": 1}, "target braking": {"b6": 0x10}}.items():
    ok = forwarded(image, 0x366, 2, awv(**k)) == [(0, awv(**k))] and forwarded(image, 0x1AC, 0, br8(1)) == [(2, br8(1))]
    ok = ok and forwarded(image, 0x366, 2, awv()) == [(0, awv())] and forwarded(image, 0x1AC, 0, br8(1)) == [(2, br8(0))]
    res[f"long mode: AWV {name} passes, brake status real only meanwhile"] = ok
  # engagement: the panda itself still sees the driver's SET release on bus 0
  image.call("set_safety_hooks", 21, 1)
  forwarded(image, 0x480, 0, bytes([0, 0, 0, 0, 0, 0, 4, 4]))
  forwarded(image, 0x38A, 0, native(1, 1 << 16))
  forwarded(image, 0x38A, 0, native(2))
  res["long mode: SET release still allows control"] = image.state()["controls_allowed"]
  for a in (0x368, 0x56A):
    res[f"long mode: radar's {a:#x} still blocked"] = forwarded(image, a, 2, bytes(8)) == []
  for name, ok in res.items():
    print(("PASS " if ok else "FAIL ") + name)
  sys.exit(0 if all(res.values()) else 1)


if __name__ == "__main__":
  main(sys.argv[1])
