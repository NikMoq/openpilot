"""10 Nm pairing: the shipped Panda image, the Panda safety source and the PQ controller limits must agree.

A mismatch (controller 1000 vs running Panda 300) made the Panda drop HCA frames and the EPS fault 0.2 s later.
"""
import hashlib
import json
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIRMWARE = ROOT / "panda/board/obj/panda.bin.signed"
MANIFEST = ROOT / "selfdrive/pandad/pq_icbm_release.json"
SAFETY = ROOT / "opendbc_repo/opendbc/safety/modes/volkswagen_pq.h"
VALUES = ROOT / "opendbc_repo/opendbc/car/volkswagen/values.py"
OBJ = 0x8B1C  # VW PQ TorqueSteeringLimits object in the ICBM image
FIELDS = {"max_torque": 0, "max_rate_up": 32, "max_rate_down": 36, "max_rt_delta": 40, "type": 44,
          "driver_torque_allowance": 48, "driver_torque_multiplier": 52}


def image_limits():
  data = FIRMWARE.read_bytes()
  return {name: struct.unpack_from("<i", data, OBJ + off)[0] for name, off in FIELDS.items()}


def source_limits():
  block = SAFETY.read_text().split("VOLKSWAGEN_PQ_STEERING_LIMITS", 1)[1].split("};", 1)[0]
  return {k: int(v) for k, v in re.findall(r"\.(\w+)\s*=\s*(\d+)", block)}


def controller_limits():
  pq = VALUES.read_text().split("if CP.flags & VolkswagenFlags.PQ:", 1)[1].split("else:", 1)[0]
  values = dict(re.findall(r"self\.(STEER_\w+)\s*=\s*(\d+)", pq))
  common = VALUES.read_text().split("class CarControllerParams", 1)[1]
  values.setdefault("STEER_DRIVER_FACTOR", re.search(r"STEER_DRIVER_FACTOR = (\d+)", common).group(1))
  return {k: int(v) for k, v in values.items()}


def test_shipped_image_matches_the_manifest():
  manifest = json.loads(MANIFEST.read_text())
  data = FIRMWARE.read_bytes()
  assert hashlib.sha256(data).hexdigest() == manifest["files"]["panda/board/obj/panda.bin.signed"]
  assert data[-128:].hex() == manifest["panda_signature_hex"]


def test_image_limits_are_the_10nm_pairing():
  assert image_limits() == {"max_torque": 1000, "max_rate_up": 6, "max_rate_down": 33, "max_rt_delta": 113,
                            "type": 1, "driver_torque_allowance": 80, "driver_torque_multiplier": 8}


def test_panda_source_matches_the_image():
  image, source = image_limits(), source_limits()
  for name in ("max_torque", "max_rate_up", "max_rate_down", "max_rt_delta", "driver_torque_allowance",
               "driver_torque_multiplier"):
    assert source[name] == image[name], name


def test_controller_never_asks_more_than_the_panda_allows():
  image, ctrl = image_limits(), controller_limits()
  assert ctrl["STEER_MAX"] == image["max_torque"]
  assert ctrl["STEER_DELTA_UP"] == image["max_rate_up"]
  assert ctrl["STEER_DELTA_DOWN"] >= image["max_rate_down"]  # Panda requires at least this release step
  assert ctrl["STEER_DRIVER_ALLOWANCE"] == image["driver_torque_allowance"]
  assert ctrl["STEER_DRIVER_MULTIPLIER"] == image["driver_torque_multiplier"]
  assert ctrl["STEER_DRIVER_FACTOR"] == 1
  # opposing driver torque that zeroes the command stays ~2 Nm, as 1.8 Nm with the stock 300/3 pair
  assert 180 <= image["driver_torque_allowance"] + image["max_torque"] / image["driver_torque_multiplier"] <= 210
