"""Faster GPS start: last position always, the time only from a clock that can be trusted (pigeond)."""
import datetime
import importlib.util
import json
import os
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("gps_assist", ROOT / "system/ubloxd/gps_assist.py")
ga = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ga)


class P:
  def __init__(self, root, value=None):
    self.root = Path(root)
    if value is not None:
      (self.root / ga.POSITION_PARAM).write_text(value)

  def get(self, key):
    p = self.root / key
    return p.read_text() if p.exists() else None

  def get_param_path(self, key=""):
    return str(self.root / key)


POS = json.dumps({"latitude": 45.059377104715075, "longitude": 38.948633429534645, "altitude": 35.9})


def test_position_message_is_ubx_mga_ini_pos_llh():
  msg = ga.position_payload(45.059377104715075, 38.948633429534645, 35.9)
  assert msg[:4] == b"\xB5\x62\x13\x40" and struct.unpack("<H", msg[4:6])[0] == 20 and len(msg) == 26
  typ, ver, lat, lon, alt, acc = struct.unpack("<BBxxiiiI", msg[6:])
  assert (typ, ver) == (1, 0)
  assert (lat, lon, alt, acc) == (450593771, 389486334, 3590, 2_000_000)


def test_last_position_read_and_rejected_when_bad(tmp_path):
  assert ga.last_position(P(tmp_path, POS)) == (45.059377104715075, 38.948633429534645, 35.9)
  for bad in ("", "{}", "not json", json.dumps({"latitude": 0, "longitude": 0}), json.dumps({"latitude": 95, "longitude": 1})):
    (tmp_path / ga.POSITION_PARAM).write_text(bad)
    assert ga.last_position(P(tmp_path)) is None
  assert ga.last_position(P(tmp_path / "missing")) is None


def test_clock_at_its_2025_default_is_not_sent(tmp_path):
  # 19.12.2026: a comma booting without internet said 2 July 2025; that must not reach the receiver.
  p = P(tmp_path, POS)
  saved = datetime.datetime(2026, 12, 19, 12, 0)
  os.utime(tmp_path / ga.POSITION_PARAM, (saved.timestamp(), saved.timestamp()))
  assert not ga.time_trusted(p, datetime.datetime(2025, 7, 2, 14, 5))
  assert ga.time_trusted(p, datetime.datetime(2026, 12, 20, 8, 0))
  assert not ga.time_trusted(p, datetime.datetime(2028, 1, 1))          # too far from any anchor
  assert not ga.time_trusted(P(tmp_path / "none"), datetime.datetime(2026, 12, 20))


def test_pigeond_uses_it():
  src = (ROOT / "system/ubloxd/pigeond.py").read_text(encoding="utf-8")
  assert "if system_time_valid() and gps_assist.time_trusted(Params()):" in src
  assert "gps_assist.position_payload(*position)" in src
  i_time, i_pos, i_assist = src.index("time_trusted"), src.index("position_payload"), src.index("AssistNowToken")
  assert i_time < i_pos < i_assist
