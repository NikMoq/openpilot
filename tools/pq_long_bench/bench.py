"""Bench for openpilot longitudinal on VW PQ, no car and no device needed.

  python bench.py <rlog.zst> [seconds]
Plays the CAN of a recorded drive into the real CarInterface with longitudinal on, and what it sends into the
shipped Panda image (ARM emulation, tools/exact_stable_icbm/raw_image.py). The acceleration asked is the one the
stock radar asked in that drive.
Fails unless:
  - every ACC_System / ACC_GRA_Anzeige / HCA_1 / LDW_1 / lead frame of ours is let out, with a valid checksum;
  - the radar's own ACC_System / ACC_GRA_Anzeige never reach the car, its AWV frame (emergency braking) always does;
  - with ACC not engaged our ACC_System is the radar's one bit for bit, except counter and checksum;
  - AWV can not be sent by openpilot at all, and no braking or acceleration goes out while controls are not allowed.
"NO DATA": the recording starts with ACC already engaged, so the Panda never sees the SET/RES button.
It says nothing about how ESP, engine and radar react: that is for the stationary and road checks.
"""
import collections
import hashlib
import sys
from pathlib import Path

import zstandard

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/exact_stable_icbm"))
from raw_image import RawExactImage

from cereal import log
from opendbc.car import structs
from opendbc.car.volkswagen.interface import CarInterface

VW_PQ, AWV, ACC, HUD = 21, 0x366, 0x368, 0x56A
SAFETY_RX = (0xD0, 0x1A0, 0x288, 0x380, 0x38A, 0x480)


def bits(data, start, size):
  return (int.from_bytes(data, "little") >> start) & ((1 << size) - 1)


def accel_of(data):
  return bits(data, 24, 11) * 0.005 - 7.22


def checksum_ok(data):
  x = 0
  for b in data[1:]:
    x ^= b
  return x == data[0]


def shipped_image():
  path = ROOT / "panda/board/obj/panda.bin.signed"
  return RawExactImage(path, hashlib.sha256(path.read_bytes()).hexdigest())


def main(path, seconds=60.0):
  data = zstandard.ZstdDecompressor().stream_reader(open(path, "rb")).read()
  batches, car = [], None
  for m in log.Event.read_multiple_bytes(data):
    if m.which() == "carParams":
      car = m.carParams.carFingerprint
    elif m.which() == "can":
      batches.append((m.logMonoTime, [(c.address, bytes(c.dat), c.src) for c in m.can]))
  fingerprint = {0: {}, 1: {}, 2: {}}
  for _, frames in batches[:300]:
    for address, dat, src in frames:
      if src in fingerprint:
        fingerprint[src][address] = len(dat)

  CP = CarInterface.get_params(car, fingerprint, [], True, False, False)
  CI = CarInterface(CP, CarInterface.get_params_sp(CP, car, fingerprint, [], True, False, False))
  assert CP.openpilotLongitudinalControl and CP.safetyConfigs[0].safetyParam == 1
  panda = shipped_image()
  panda.call("set_safety_hooks", VW_PQ, 1)
  allowed = panda.symbols["controls_allowed"]

  n, start, radar = collections.Counter(), batches[0][0], None
  for t, frames in batches:
    if (t - start) / 1e9 > seconds:
      break
    panda.clock(t, start)
    for address, dat, src in frames:
      if src == 2:
        n[f"radar {address:x} to car"] += len(panda.rx(address, 2, dat)[0]["0"])
        n[f"radar {address:x}"] += 1
        radar = dat if address == ACC else radar
      elif src == 0 and address in SAFETY_RX:
        panda.rx(address, 0, dat)
    out = CI.update([(t, frames)])
    CS = out[0] if isinstance(out, tuple) else out
    CC = structs.CarControl()
    CC.enabled = bool(panda.read(allowed, 1)[0])
    CC.longActive = CC.enabled and not CS.gasPressed
    radar_active = radar is not None and bits(radar, 23, 1) == 1
    CC.actuators.accel = float(min(max(accel_of(radar), -3.5), 2.0)) if radar_active else 0.0
    CC.actuators.longControlState = "pid"
    for address, dat, bus in CI.apply(CC.as_reader(), structs.CarControlSP(), t)[1]:
      dat = bytes(dat)
      n[f"ours {address:x}"] += 1
      n["ours blocked"] += not panda.tx(address, bus, dat)[0][str(bus)]
      if address == ACC:
        n["bad checksum"] += not checksum_ok(dat)
        n["active frames"] += CC.longActive
        if radar is not None and not CC.longActive and bits(radar, 12, 2) == 2:
          n["idle compared"] += 1
          n["idle differs"] += bits(dat, 12, 52) != bits(radar, 12, 52)

  def acc_frame(accel):
    raw = 1 << 12 | 1 << 19 | 1 << 23 | round((accel + 7.22) / 0.005) << 24
    return raw.to_bytes(8, "little")

  def sent(address, dat):
    return len(panda.tx(address, 0, dat)[0]["0"])

  limits = {}
  for state in (0, 1):
    panda.cpu.mem_write(allowed, bytes([state]))
    limits[state] = [a for a in (-7.0, -3.505, -3.5, -1.0, 0.0, 2.0, 2.005) if sent(ACC, acc_frame(a))]
    n["AWV sent by openpilot"] += sent(AWV, bytes(8))

  results = {
    "all our frames let out": n["ours blocked"] == 0 and n["ours 368"] > 0 and n["ours 56a"] > 0 and n["ours 631"] > 0,
    "checksums": n["bad checksum"] == 0,
    "radar ACC replaced": n["radar 368"] > 0 and n["radar 368 to car"] == 0 == n["radar 56a to car"],
    "emergency braking frame passes": 0 < n["radar 366"] == n["radar 366 to car"],
    "idle frame as the radar's": n["idle differs"] == 0 if n["idle compared"] else None,
    "driver engages in this recording": True if n["active frames"] else None,
    "accel limits": limits == {0: [], 1: [-3.5, -1.0, 0.0, 2.0]},
    "AWV never from openpilot": n["AWV sent by openpilot"] == 0,
    "no relay malfunction": not panda.state()["relay_malfunction"],
  }
  for name, ok in results.items():
    print(({True: "PASS ", False: "FAIL ", None: "NO DATA "}[ok]) + name)
  print(dict(n), limits)
  sys.exit(1 if False in results.values() else 0)


if __name__ == "__main__":
  main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 60.0)
