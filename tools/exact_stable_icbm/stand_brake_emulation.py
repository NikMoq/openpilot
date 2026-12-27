"""ARM emulation: the driver brakes a standing car with the stock ACC active (safety param 0); openpilot is allowed
again on the release and in no other case. Real safety, real CAN path of the built image.
Usage: python stand_brake_emulation.py <signed or unsigned image>"""
import hashlib
import sys
from pathlib import Path

from long_radar_emulation import xored
from raw_image import RawExactImage, native


class Car:
  def __init__(self, path, param=0):
    self.i, self.t = RawExactImage(path, hashlib.sha256(Path(path).read_bytes()).hexdigest()), 0
    self.n = 0
    self.i.clock(0, 0)
    self.i.call("set_safety_hooks", 21, param)

  def frame(self, brake=0, cruise=1, speed=0, dt=20000, bus=0):
    self.t += dt
    self.i.clock(self.t * 1000, 0)
    self.i.rx(0x1A0, 0, bytes([0, 0, (speed << 1) & 0xFE, speed >> 7, 0, 0, 0, 0]))
    self.n = (self.n + 1) % 16
    self.i.rx(0x0D0, 0, xored([0, self.n << 4, 0, 0, 0, 0]))
    self.i.rx(0x380, 0, bytes(8))
    self.i.rx(0x480, 0, bytes(8))
    self.i.rx(0x38A, 0, native(self.n))
    self.i.rx(0x288, bus, bytes([0, 0, cruise << 6 | brake, 0, 0, 0, 0, 0]))
    return self.on()

  def on(self):
    return self.i.state()["controls_allowed"]

  def ram(self, name, value):
    self.i.cpu.mem_write(self.i.symbols[name], bytes([value]))

  def engaged(self):
    self.frame(cruise=0)
    assert self.frame(cruise=1), "engages on the cruise edge as before"
    return self


def main(path):
  res = {}
  c = Car(path).engaged()
  held = [c.frame(brake=1) for _ in range(300)]
  res["brake at a standstill still ends openpilot"] = not any(held)
  res["release with the cruise active: allowed again"] = c.frame() and c.frame()
  res["again and again"] = all(not c.frame(brake=1) and c.frame() for _ in range(10))
  res["overridden cruise (status 2) counts as active"] = not c.frame(brake=1, cruise=2) and c.frame(cruise=2)

  def press(before=None, during=None, param=0):
    c = Car(path, param).engaged()
    if before:
      before(c)
    first = c.frame(brake=1)
    if during:
      during(c)
    return not first and not c.frame() and not c.frame()
  res["openpilot was off: stays off"] = press(before=lambda c: c.ram("controls_allowed", 0))
  c = Car(path).engaged(); c.frame(1); c.frame(1, 0)
  res["cruise dropped and off on release: stays off"] = not c.frame(0, 0)
  c = Car(path).engaged(); c.frame(1); c.frame(1, 3)
  res["cruise fault: stays off"] = not c.frame(0, 3)
  res["rolled during the press: stays off"] = press(during=lambda c: c.frame(1, 1, 3))
  res["frames lost for 0.2 s: stays off"] = press(during=lambda c: c.frame(1, 1, 0, 200000))
  for name in ("relay_malfunction", "heartbeat_lost", "safety_rx_checks_invalid"):
    res[name + " during the press: stays off"] = press(during=lambda c, n=name: (c.ram(n, 1), c.frame(1), c.ram(n, 0)))
  c = Car(path).engaged(); c.frame(0, 1, 500)
  res["brake on the move: stays off"] = not c.frame(1, 1, 500) and not c.frame(1, 1, 0) and not c.frame(0, 1, 0)
  c = Car(path).engaged(); c.frame(1); c.frame(0, 1, 0, 20000, 2)
  res["the same frame from the radar side means nothing"] = not c.on()
  c = Car(path, 1); c.frame(0, 1); c.ram("controls_allowed", 1); c.frame(1)
  res["openpilot longitudinal (param 1): unchanged, stays off"] = not c.frame(0) and not c.frame(0)
  for name, ok in res.items():
    print(("PASS " if ok else "FAIL ") + name)
  sys.exit(not all(res.values()))


if __name__ == "__main__":
  main(sys.argv[1])
