"""ARM emulation: the stock radar runs its own ACC next to openpilot longitudinal (safety param 3).

The real image forwards the frames; the radar and the engine are small models with the timing of the 18.12 and
22.12.2026 recordings: the radar engages on SET/RES, leaves without an engine confirmation after 0.42 s, on the brake
and 3 s after a stop, and takes "engine cruise active while I am in standby" for a fault after 0.4 s.
Usage: python active_radar_emulation.py <signed or unsigned image>
"""
import hashlib
import sys
from pathlib import Path

from long_radar_emulation import forwarded, xored
from raw_image import RawExactImage, native

SET, RES, UP = 1 << 16, 1 << 17, 1 << 11
STEP = 0.02


def acs(status):
  return xored([0, status << 4, 0, 0, 0, 0, 0, 0])


def mo2(status, brake=0):
  return bytes([0x11, 0x22, (status << 6) | brake * 3, 0x44, 0x55, 0x66, 0x77, 0x88])


def mo3(engine_follows, gas=0):
  return bytes([1, 2, gas, 4, 0x12 | (0 if engine_follows else 0x20), 6, 7, 8])


def br8(acc):
  return xored([0, 0x05 | (acc << 4), 0x7F, 0x7F, 0x10, (acc << 7) | 0x21, 0xE8, 0x01])


class World:
  def __init__(self, path, param):
    raw = Path(path).read_bytes()
    self.image, self.t, self.n = RawExactImage(path, hashlib.sha256(raw).hexdigest()), 0.0, 0
    assert self.image.call("set_safety_hooks", 21, param) == 0
    self.param, self.radar, self.engine = param, 2, 0
    self.confirmed, self.mismatch, self.stopped, self.press_seen, self.log = 0.0, 0.0, 0.0, 0, []
    self.car_acc, self.res_seen = [], 0

  def ram(self, name, value):
    self.image.cpu.mem_write(self.image.symbols[name], bytes([value]))

  def step(self, op=False, buttons=0, gas=0, brake=0, moving=True, radar_on=True):
    """op: openpilot requests acceleration on the car bus, the engine answers 40 ms later"""
    self.t += STEP
    self.n = (self.n + 1) % 16
    self.image.clock(int(self.t * 1e9), 0)
    for name, value in (("controls_allowed", op or bool(gas and self.engaged)), ("vehicle_moving", moving), ("brake_pressed", brake), ("gas_pressed", gas)):
      self.ram(name, value)
    self.engine = 1 if op and self.op_before else 0
    self.op_before = op
    if radar_on:
      self.car_acc += forwarded(self.image, 0x368, 2, acs(self.radar))
    seen = {}
    for addr, dat in ((0x288, mo2(self.engine, brake)), (0x380, mo3(self.engine, gas)), (0x1AC, br8(self.engine)), (0x38A, native(self.n, buttons))):
      out = forwarded(self.image, addr, 0, dat)
      assert len(out) == 1 and out[0][0] == 2, hex(addr)
      seen[addr] = out[0][1]
    gra = int.from_bytes(seen[0x38A], "little")
    assert seen[0x38A] == native(self.n, gra & (SET | RES | UP)), "button frame checksum"
    self.view = (seen[0x288][2] >> 6, seen[0x380][4] >> 5 & 1, seen[0x1AC][1] >> 4 & 1)
    self.res_seen += bool(gra & RES) and not buttons
    self.model_radar(gra, brake, moving)
    self.log.append((round(self.t, 2), self.radar, self.engine, self.view))

  engaged, op_before = False, False

  def model_radar(self, gra, brake, moving):
    pressed, before = bool(gra & (SET | RES)), self.press_seen
    self.press_seen = self.press_seen + 1 if pressed else 0
    engine = self.view[0]
    if self.radar == 1:
      self.confirmed = 0.0 if engine in (1, 2) else self.confirmed + STEP
      self.stopped = 0.0 if moving else self.stopped + STEP
      if brake or self.confirmed > 0.4 or self.stopped > 3.0:
        self.radar, self.mismatch = 2, 0.0
    elif self.radar == 2:
      self.mismatch = self.mismatch + STEP if engine in (1, 2) else 0.0
      if self.mismatch > 0.4:
        self.radar = 3
      elif before >= 2 and not pressed and not brake:   # engages on the release, as recorded
        self.radar, self.confirmed, self.stopped = 1, 0.0, 0.0

  def run(self, seconds, **kw):
    for _ in range(round(seconds / STEP)):
      self.step(**kw)
    return self.radar


def main(path):
  res = {}
  w = World(path, 3)
  w.engaged = True
  w.run(1.0)
  w.run(0.14, buttons=SET)
  w.run(0.04)
  res["radar hears SET and engages"] = w.radar == 1
  res["radar stays active while openpilot drives"] = w.run(20.0, op=True) == 1 and w.view == (1, 0, 1)
  res["gas: shown as overridden, radar stays"] = w.run(4.0, gas=60) == 1 and w.view[:2] == (2, 0)
  res["after the gas: the real status again"] = w.run(2.0, op=True) == 1 and w.view == (1, 0, 1)
  res["stop: the radar leaves, openpilot holds, no fault"] = w.run(30.0, op=True, moving=False) == 2 and w.view == (0, 1, 0)
  res["standing: no button is pressed for the radar"] = w.res_seen == 0
  res["driving again: RES on bus 2 brings the radar back"] = w.run(2.0, op=True) == 1 and 0 < w.res_seen <= 9
  res["brake: both leave, no fault"] = w.run(5.0, brake=1) == 2
  presses = w.res_seen
  res["openpilot off: no button is pressed for the radar"] = w.run(10.0) == 2 and w.res_seen == presses
  w.run(3.0, op=True)
  res["openpilot alone again: the radar follows"] = w.radar == 1
  res["openpilot leaves: the radar drops out without a fault"] = w.run(5.0) == 2
  res["the radar's ACC frame never reaches the car"] = w.car_acc == []

  w = World(path, 3)
  w.engaged = True
  res["radar never engaged by the driver: never pressed for it, no fault"] = w.run(20.0, op=True) == 2 and w.res_seen == 0
  w = World(path, 3)
  w.engaged = True
  w.run(0.14, buttons=SET)
  w.run(1.0, op=True)
  w.radar = 1
  for _ in range(100):
    w.step(op=True, radar_on=False)
  res["radar silent: standby view"] = w.view == (0, 1, 0)

  w = World(path, 3)
  w.engaged = True
  w.run(0.14, buttons=SET)
  w.run(1.0, op=True)
  w.model_radar = lambda *_: None
  w.radar = 2
  w.run(60.0, op=True)
  res["a radar that does not come back: three presses, then none"] = 0 < w.res_seen <= 27

  fault = mo2(3)
  res["a real engine fault is shown as it is"] = forwarded(w.image, 0x288, 0, fault) == [(2, fault)]
  bad = bytes([br8(1)[0] ^ 1]) + br8(1)[1:]
  res["a broken brake frame is not repaired"] = forwarded(w.image, 0x1AC, 0, bad) == [(2, bad)]
  bad = bytes([acs(1)[0] ^ 1]) + acs(1)[1:]
  forwarded(w.image, 0x368, 2, bad)
  res["a broken radar frame changes nothing"] = forwarded(w.image, 0x288, 0, mo2(1)) == [(2, mo2(0))]
  awv = xored([0, 5, 0x80, 0, 0, 0, 0x80, 0xD0])
  res["emergency braking passes"] = forwarded(w.image, 0x366, 2, awv) == [(0, awv)]

  w1 = World(path, 1)
  w1.engaged = True
  w1.run(0.14, buttons=SET)
  w1.run(5.0, op=True)
  res["param 1 as before: the radar stays in standby"] = w1.radar == 2 and w1.res_seen == 0 and w1.view == (0, 1, 0)
  for name, ok in res.items():
    print(("PASS " if ok else "FAIL ") + name)
  sys.exit(0 if all(res.values()) else 1)


if __name__ == "__main__":
  main(sys.argv[1])
