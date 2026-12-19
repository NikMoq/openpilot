"""Our "comma Connect" on the device: drive stats for the UI window, the CONNECT item, no comma/Mr.One servers."""
import json
import os
import time
from pathlib import Path

import pytest

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from openpilot.sunnypilot.diag import connectd

ROOT = Path(__file__).resolve().parents[2]
DAY = 24 * 3600


def _seg(rd, name, age=600):
  d = rd / name
  d.mkdir(parents=True)
  (d / "qlog.zst").write_bytes(b"q")
  (d / "rlog.zst").write_bytes(b"r")
  t = time.time() - age  # noqa: TID251
  for p in (d, *d.iterdir()):
    os.utime(p, (t, t))
  return d


def test_stats_all_time_and_past_week_in_the_units_the_ui_expects():
  now = 2_000_000_000
  data = {"routes": {}, "segments": []}
  connectd.add_segment(data, "00000005--a", "00000005--a--0", {"start": now - 30 * DAY, "minutes": 1.0, "meters": 1000})
  connectd.add_segment(data, "00000005--a", "00000005--a--1", {"start": now - 30 * DAY + 60, "minutes": 1.0, "meters": 609.344})
  connectd.add_segment(data, "00000010--b", "00000010--b--0", {"start": now - 2 * DAY, "minutes": 30.0, "meters": 16093.44})
  connectd.add_segment(data, "00000011--c", "00000011--c--0", {"start": now - DAY, "minutes": 5.0, "meters": 120})  # parked: crept 120 m
  s = connectd.summary(data, now)
  assert s["all"] == {"routes": 2, "distance": 11.0, "minutes": 32.0}     # miles: the UI converts to km itself
  assert s["week"] == {"routes": 1, "distance": 10.0, "minutes": 30.0}


def test_scan_counts_each_closed_segment_once_and_keeps_history(tmp_path, monkeypatch):
  rd, path = tmp_path / "realdata", tmp_path / "drivestats.json"
  _seg(rd, "00000010--8ef75fc22e--1", age=900)
  _seg(rd, "00000010--8ef75fc22e--2", age=800)
  _seg(rd, "00000010--8ef75fc22e--3", age=0)                      # still being written: not yet
  calls = []

  def fake(q):
    calls.append(q.parent.name)
    return {"start": 1_797_000_000, "minutes": 1.0, "meters": 900.0}
  monkeypatch.setattr(connectd, "segment_stats", fake)
  assert connectd.scan(rd, path) == 2 and connectd.scan(rd, path) == 0
  data = connectd.load(path)
  assert data["routes"]["00000010--8ef75fc22e"]["meters"] == 1800.0 and len(calls) == 2
  for d in rd.iterdir():                                           # the deleter takes the segments...
    for f in d.iterdir():
      f.unlink()
    d.rmdir()
  assert connectd.load(path)["routes"]["00000010--8ef75fc22e"]["minutes"] == 2.0   # ...the count stays


def test_a_broken_log_is_skipped_not_fatal(tmp_path, monkeypatch):
  rd, path = tmp_path / "realdata", tmp_path / "drivestats.json"
  _seg(rd, "00000010--8ef75fc22e--1", age=900)
  _seg(rd, "00000010--8ef75fc22e--2", age=0)
  monkeypatch.setattr(connectd, "segment_stats", lambda q: (_ for _ in ()).throw(ValueError("bad zstd")))
  assert connectd.scan(rd, path) == 1 and connectd.scan(rd, path) == 0
  assert connectd.load(path)["routes"] == {}


def test_local_api_answers_what_the_ui_asks(monkeypatch, tmp_path):
  monkeypatch.setattr(connectd, "STATS", tmp_path / "none.json")
  monkeypatch.setattr(connectd, "load", lambda path=None: {"routes": {}, "segments": []})
  assert connectd.answer("/v1.1/devices/MR-ONE-49dd2b9f6b/stats") == {"all": {"routes": 0, "distance": 0.0, "minutes": 0},
                                                                        "week": {"routes": 0, "distance": 0.0, "minutes": 0}}
  assert connectd.answer("/v1.1/devices/MR-ONE-49dd2b9f6b/") == {"is_paired": True, "prime_type": 0}   # no pairing QR
  assert connectd.answer("/v1/devices/x/firehose_stats?x=1") == {"firehose": 0}
  assert connectd.answer("/v2/pilotauth/") is None


def test_connect_item_follows_our_server_channel(tmp_path):
  status = tmp_path / "status.json"
  now = 1_797_000_000
  status.write_text(json.dumps({"state": "connected", "updated_at": now - 10}))
  assert connectd.channel_online(status, now)
  assert not connectd.channel_online(status, now + 300)            # diagd stopped writing: stale
  status.write_text(json.dumps({"state": "connecting", "updated_at": now}))
  assert not connectd.channel_online(status, now)
  assert not connectd.channel_online(tmp_path / "missing.json", now)

  class P:
    def __init__(self):
      self.v = {}

    def put(self, k, v):
      self.v[k] = v

    def remove(self, k):
      self.v.pop(k, None)
  p = P()
  connectd.update_ping(p, True)
  assert isinstance(p.v["LastAthenaPingTime"], int) and p.v["LastAthenaPingTime"] > 0
  connectd.update_ping(p, False)
  assert "LastAthenaPingTime" not in p.v


def test_ui_talks_to_connectd_not_to_comma_or_mr_one():
  sh = (ROOT / "launch_openpilot.sh").read_text(encoding="utf-8")
  assert f"export API_HOST='http://127.0.0.1:{connectd.PORT}'" in sh
  assert "mr-one" not in sh and "ATHENA_HOST" not in sh
  cfg = (ROOT / "system/manager/process_config.py").read_text(encoding="utf-8")
  assert 'PythonProcess("connectd", "sunnypilot.diag.connectd", always_run)' in cfg


def test_segment_stats_from_a_real_qlog():
  zstandard = pytest.importorskip("zstandard")
  from cereal import log
  msgs = []
  clocks = log.Event.new_message(logMonoTime=1_000_000_000)
  clocks.init("clocks").wallTimeNanos = 1_797_000_000_000_000_000
  msgs.append(clocks)
  for i in range(101):                                             # 10 s at 10 m/s, 10 Hz
    e = log.Event.new_message(logMonoTime=1_000_000_000 + i * 100_000_000)
    e.init("carState").vEgo = 10.0
    msgs.append(e)
  raw = b"".join(m.to_bytes() for m in msgs)
  q = Path(os.environ.get("TMPDIR", "/tmp")) / "connectd_test_qlog.zst"
  q.write_bytes(zstandard.ZstdCompressor().compress(raw))
  st = connectd.segment_stats(q)
  assert st == {"start": 1_797_000_000, "minutes": round(10 / 60, 3), "meters": 100.0, "sure": False}   # clock only


def test_route_time_comes_from_the_first_minute_where_gps_and_clock_agree():
  # 17.12.2026: the first minutes said 2 July 2025 (device clock not set yet), GPS came a bit later.
  real = 1_797_440_400                                             # 17.12.2026 17:00 UTC
  data = {"routes": {}, "segments": []}
  connectd.add_segment(data, "00000008--c", "00000008--c--0", {"start": 1_751_465_160, "minutes": 1, "meters": 900})
  connectd.add_segment(data, "00000008--c", "00000008--c--1", {"start": 1_751_465_220, "minutes": 1, "meters": 900})
  assert data["routes"]["00000008--c"]["start"] == 1_751_465_160  # nothing sure yet: the best we have
  connectd.add_segment(data, "00000008--c", "00000008--c--2", {"start": real + 120, "minutes": 1, "meters": 900, "sure": True})
  connectd.add_segment(data, "00000008--c", "00000008--c--3", {"start": real + 180, "minutes": 1, "meters": 900, "sure": True})
  assert data["routes"]["00000008--c"]["start"] == real           # counted back two minutes from segment 2
  assert connectd.summary(data, real + 3 * DAY)["week"]["routes"] == 1
