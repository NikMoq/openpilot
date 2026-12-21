import hashlib
import importlib.util
import io
import os
import time
from pathlib import Path

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from openpilot.sunnypilot.diag import logpushd

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("comma_log_receive", ROOT / "tools/remote_diag/comma_log_receive.py")
receiver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receiver)


def _seg(realdata, name, files=("rlog.zst", "qlog.zst"), lock=False, age=0):
  d = realdata / name
  d.mkdir(parents=True)
  for f in files:
    (d / f).write_bytes(name.encode() + f.encode())
  if lock:
    (d / "rlog.lock").write_text("")
  t = time.time() - age  # noqa: TID251
  os.utime(d, (t, t))
  return d


def test_only_closed_segments_are_pushed_oldest_first(tmp_path):
  rd = tmp_path / "realdata"
  _seg(rd, "00000005--f6ae5efaba--10", age=30)
  _seg(rd, "00000005--f6ae5efaba--2", age=50)
  _seg(rd, "00000005--f6ae5efaba--11", lock=True, age=20)
  _seg(rd, "00000005--f6ae5efaba--12", age=0)          # newest: loggerd writes it
  (rd / "boot").mkdir()
  (rd / "crash").mkdir()
  rels = [r for r, _ in logpushd.pending_files(rd, tmp_path / "icbm", set(), 0)]
  assert rels == ["00000005--f6ae5efaba--2/rlog.zst", "00000005--f6ae5efaba--2/qlog.zst",
                  "00000005--f6ae5efaba--10/rlog.zst", "00000005--f6ae5efaba--10/qlog.zst"]
  done = {"00000005--f6ae5efaba--2/rlog.zst"}
  assert "00000005--f6ae5efaba--2/rlog.zst" not in [r for r, _ in logpushd.pending_files(rd, tmp_path / "icbm", done, 0)]


def test_icbm_files_wait_until_their_hour_is_over(tmp_path):
  icbm = tmp_path / "icbm"
  icbm.mkdir()
  (icbm / "icbm_19700101_00.csv").write_text("x")
  (icbm / "icbm_19700101_01.csv").write_text("y")
  rels = [r for r, _ in logpushd.pending_files(tmp_path / "none", icbm, set(), 3600.5)]
  assert rels == ["icbm_log/icbm_19700101_00.csv"]
  assert all(logpushd.remote_path(r) for r in rels)


def _put(root, rel, data, digest=None, size=None):
  cmd = f"put {rel} {len(data) if size is None else size} {digest or hashlib.sha256(data).hexdigest()}"
  return receiver.receive(cmd, io.BytesIO(data), str(root))


def test_receiver_keeps_only_complete_verified_files(tmp_path):
  rel = "00000005--f6ae5efaba--3/rlog.zst"
  assert _put(tmp_path, rel, b"abc" * 1000) == "OK"
  assert (tmp_path / rel).read_bytes() == b"abc" * 1000
  assert _put(tmp_path, "00000005--f6ae5efaba--4/rlog.zst", b"short", size=99).startswith("ERR mismatch")
  assert _put(tmp_path, "00000005--f6ae5efaba--4/rlog.zst", b"data", digest="0" * 64).startswith("ERR mismatch")
  assert not (tmp_path / "00000005--f6ae5efaba--4/rlog.zst").exists()
  assert not list(tmp_path.rglob("*.part"))


def test_receiver_refuses_anything_but_a_log_put(tmp_path):
  for cmd in ("", "ls", "put ../etc/passwd 1 " + "0" * 64, "put /etc/passwd 1 " + "0" * 64,
              "put 00000005--f6ae5efaba--3/xcamera.hevc 1 " + "0" * 64, "put 00000005--f6ae5efaba--3/rlog.bz2 1 " + "0" * 64, "put x 1 2 3",
              "rm 00000005--f6ae5efaba--3/rlog.zst 1 " + "0" * 64):
    assert receiver.receive(cmd, io.BytesIO(b"x"), str(tmp_path)) == "ERR bad request"
  assert not any(tmp_path.iterdir())


def test_last_segment_of_a_drive_goes_once_loggerd_left_it(tmp_path):
  # 17.12.2026: the final minute of the evening drive stayed on the comma until the next drive.
  rd = tmp_path / "realdata"
  last = _seg(rd, "00000008--c07dc51b82--106", age=0)
  now = time.time()  # noqa: TID251
  assert last not in logpushd.closed_segments(rd, now)                    # just written: maybe still open
  assert last in logpushd.closed_segments(rd, now + logpushd.SETTLE_S + 1)  # quiet: finished
  (last / "rlog.lock").write_text("")
  assert last not in logpushd.closed_segments(rd, now)                     # rlog.zst written behind its lock


def test_a_lock_left_behind_does_not_hold_the_segment_forever(tmp_path):
  # 18.12.2026: switching "Logs + video" off stopped encoderd mid-segment; its fcamera/ecamera/qcamera
  # locks stayed, and the segment's logs would never have gone up.
  rd = tmp_path / "realdata"
  seg = _seg(rd, "00000009--e906cd201d--36", files=("rlog.zst", "qlog.zst", "fcamera.hevc", "qcamera.ts"), age=600)
  _seg(rd, "00000009--e906cd201d--37", age=0)                                # newer segment of the same drive
  for name in ("fcamera.hevc.lock", "qcamera.ts.lock"):
    (seg / name).write_text("")
  now = time.time()  # noqa: TID251
  old = now - 600
  for f in seg.iterdir():
    os.utime(f, (old, old))
  assert seg in logpushd.closed_segments(rd, now)
  (seg / "fcamera.hevc").write_bytes(b"still encoding")                     # data behind a lock moves: open
  assert seg not in logpushd.closed_segments(rd, now)
  assert seg in logpushd.closed_segments(rd, now + logpushd.SETTLE_S + 1)


def test_recorded_video_goes_up_unless_the_switch_is_off():
  from openpilot.sunnypilot.diag.logpush_mode import LOGS, OFF, VIDEO
  assert logpushd.sends_video(VIDEO) and logpushd.sends_video(LOGS)
  assert not logpushd.sends_video(OFF)


def test_video_goes_after_all_logs(tmp_path):
  rd = tmp_path / "realdata"
  files = ("rlog.zst", "qlog.zst", "fcamera.hevc", "ecamera.hevc", "qcamera.ts")
  _seg(rd, "00000009--0123456789--0", files=files, age=300)
  _seg(rd, "00000009--0123456789--1", files=files, age=200)
  logs_only = [r for r, _ in logpushd.pending_files(rd, tmp_path / "icbm", set(), time.time() + 1000)]  # noqa: TID251
  assert logs_only and all(r.endswith(".zst") for r in logs_only)
  rels = [r for r, _ in logpushd.pending_files(rd, tmp_path / "icbm", set(), time.time() + 1000, video=True)]  # noqa: TID251
  assert rels[:len(logs_only)] == logs_only
  assert rels[len(logs_only):] == [f"00000009--0123456789--{i}/{n}" for i in (0, 1)
                                   for n in ("fcamera.hevc", "ecamera.hevc", "qcamera.ts")]
  assert all(logpushd.remote_path(r) for r in rels)


def test_receiver_takes_camera_files(tmp_path):
  for name in ("fcamera.hevc", "ecamera.hevc", "dcamera.hevc", "qcamera.ts"):
    assert _put(tmp_path, f"00000009--0123456789--0/{name}", b"video") == "OK"


ED_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
ED_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def test_each_listed_car_gets_its_own_folder_and_the_first_car_keeps_device(tmp_path):
  devices = tmp_path / "devices"
  devices.write_text(f"caddy2 {ED_B}\n# comment\nbad/name {ED_A}\ndevice {ED_A}\n")
  auth = tmp_path / "auth"
  base = str(tmp_path / "srv")
  auth.write_text(f"publickey {ED_B}\n")
  assert receiver.device_root(str(auth), str(devices), base) == os.path.join(base, "caddy2")
  auth.write_text(f"publickey {ED_A}\n")                        # first car: not listed under a real name
  assert receiver.device_root(str(auth), str(devices), base) == os.path.join(base, "device")
  assert receiver.device_root(None, str(devices), base) == os.path.join(base, "device")
  assert receiver.device_root(str(tmp_path / "none"), str(devices), base) == os.path.join(base, "device")
  assert receiver.device_root(str(auth), str(tmp_path / "none"), base) == os.path.join(base, "device")
  # same ICBM hour from two cars no longer collides
  auth.write_text(f"publickey {ED_B}\n")
  for root in (receiver.device_root(str(auth), str(devices), base), os.path.join(base, "device")):
    assert _put(root, "icbm_log/icbm_20261218_10.csv", root.encode()) == "OK"
  assert (tmp_path / "srv/caddy2/icbm_log/icbm_20261218_10.csv").read_bytes() != \
         (tmp_path / "srv/device/icbm_log/icbm_20261218_10.csv").read_bytes()


class _Params:
  def get_bool(self, key):
    return False


def _sandbox(tmp_path, monkeypatch, mode=1):
  diag = tmp_path / "diag"
  (diag / "private").mkdir(parents=True)
  (diag / "logpush.json").write_text('{"host": "h", "port": 22, "user": "u", "host_key": "ssh-ed25519 AAAA"}')
  (diag / "private" / "logpush_ed25519").write_text("k")
  for name, path in (("DIAG", diag), ("CONFIG", diag / "logpush.json"), ("KEY", diag / "private" / "logpush_ed25519"),
                     ("STATE", diag / "logpush" / "uploaded.txt"), ("SKIPPED", diag / "logpush" / "skipped.txt"),
                     ("STATUS", diag / "logpush" / "status.json"), ("REALDATA", tmp_path / "realdata"),
                     ("ICBM_DIR", diag / "icbm_log")):
    monkeypatch.setattr(logpushd, name, path)
  monkeypatch.setattr(logpushd, "has_default_route", lambda: True)
  monkeypatch.setattr(logpushd, "routes", lambda cfg, kh: [["ssh"]])
  monkeypatch.setattr(logpushd, "read_mode", lambda params: mode)
  return diag


def test_a_file_the_server_refuses_for_good_does_not_block_the_queue(tmp_path, monkeypatch):
  diag = _sandbox(tmp_path, monkeypatch)
  rd = tmp_path / "realdata"
  _seg(rd, "00000010--8ef75fc22e--1", age=300)
  _seg(rd, "00000010--8ef75fc22e--2", age=200)
  _seg(rd, "00000010--8ef75fc22e--3", age=100)
  sent = []

  def fake(base, rel, path):
    if rel == "00000010--8ef75fc22e--1/rlog.zst":
      return "rejected"
    sent.append(rel)
    return "ok"

  logpushd.push_pass(_Params(), fake)
  assert sent == ["00000010--8ef75fc22e--1/qlog.zst", "00000010--8ef75fc22e--2/rlog.zst",  # newest (--3) still open
                  "00000010--8ef75fc22e--2/qlog.zst"]
  assert (diag / "logpush" / "skipped.txt").read_text().split() == ["00000010--8ef75fc22e--1/rlog.zst"]
  sent.clear()
  logpushd.push_pass(_Params(), fake)                       # skipped and sent files are not retried
  assert sent == []


def test_a_failed_send_stops_the_pass_and_retries_soon(tmp_path, monkeypatch):
  diag = _sandbox(tmp_path, monkeypatch)
  _seg(tmp_path / "realdata", "00000010--8ef75fc22e--1", age=300)
  _seg(tmp_path / "realdata", "00000010--8ef75fc22e--2", age=200)
  calls = []
  pause = logpushd.push_pass(_Params(), lambda b, r, p: calls.append(r) or "failed")
  assert len(calls) == 1 and pause == logpushd.RETRY_S
  assert '"state": "error"' in (diag / "logpush" / "status.json").read_text()


def test_the_loop_survives_any_error(monkeypatch):
  passes = []

  def boom(params):
    passes.append(1)
    if len(passes) == 1:
      raise FileNotFoundError("segment deleted under us")
    raise SystemExit                                          # end the test after the second pass

  sleeps = []
  monkeypatch.setattr(logpushd, "push_pass", boom)
  monkeypatch.setattr(logpushd, "write_status", lambda **kw: None)
  monkeypatch.setattr(logpushd.time, "sleep", sleeps.append)
  import sys
  import types
  monkeypatch.setitem(sys.modules, "openpilot.common.params", types.SimpleNamespace(Params=lambda: None))
  try:
    logpushd.main()
  except SystemExit:
    pass
  assert len(passes) == 2 and sleeps == [logpushd.RETRY_S]


class _Driving(_Params):
  def get_bool(self, key):
    return key == "IsOnroad"


def test_while_driving_logs_go_up_and_video_waits_for_the_parking(tmp_path, monkeypatch):
  # 18.12.2026: a driving comma sits at load 7-9, so with the old 7.5 limit nothing went up on the road.
  _sandbox(tmp_path, monkeypatch, mode=2)
  monkeypatch.setattr(logpushd, "device_busy", lambda: None)
  files = ("rlog.zst", "qlog.zst", "fcamera.hevc", "qcamera.ts")
  _seg(tmp_path / "realdata", "00000010--8ef75fc22e--1", files=files, age=300)
  _seg(tmp_path / "realdata", "00000010--8ef75fc22e--2", files=files, age=200)
  sent = []
  logpushd.push_pass(_Driving(), lambda b, r, p: sent.append(r) or "ok")
  assert sent == ["00000010--8ef75fc22e--1/rlog.zst", "00000010--8ef75fc22e--1/qlog.zst"]
  logpushd.push_pass(_Params(), lambda b, r, p: sent.append(r) or "ok")     # parked: the video follows
  assert "00000010--8ef75fc22e--1/fcamera.hevc" in sent and "00000010--8ef75fc22e--1/qcamera.ts" in sent
  assert 7.5 < logpushd.MAX_LOAD1 <= 12


def _srv_seg(base, car, name, files, mtime):
  d = base / car / name
  d.mkdir(parents=True)
  for f in files:
    (d / f).write_bytes(b"x" * 10)
  os.utime(d, (mtime, mtime))
  return d


def test_server_deletes_oldest_segments_of_any_car_whole(tmp_path):
  old = _srv_seg(tmp_path, "caddy4maxi", "00000001--aaaaaaaaaa--0", ["rlog.zst", "qlog.zst", "fcamera.hevc"], 1000)
  mid = _srv_seg(tmp_path, "device", "00000002--bbbbbbbbbb--0", ["rlog.zst", "qlog.zst"], 2000)
  new = _srv_seg(tmp_path, "device", "00000003--cccccccccc--0", ["rlog.zst", "qlog.zst"], 3000)
  (tmp_path / "device" / "icbm_log").mkdir()
  (tmp_path / "device" / "icbm_log" / "icbm_20261221_10.csv").write_bytes(b"x")

  def free(_):  # 8 files: enough space once the oldest segment (3 files) is gone
    return 10 if sum(1 for p in tmp_path.rglob("*") if p.is_file()) <= 5 else 0

  assert receiver.prune(str(tmp_path), 5, free=free) == 3
  assert not old.exists()
  assert (mid / "rlog.zst").exists() and (mid / "qlog.zst").exists() and (new / "rlog.zst").exists()
  assert (tmp_path / "device" / "icbm_log" / "icbm_20261221_10.csv").exists()


def test_server_spares_the_segment_being_received(tmp_path):
  old = _srv_seg(tmp_path, "device", "00000001--aaaaaaaaaa--0", ["rlog.zst", "qlog.zst"], 1000)
  cur = _srv_seg(tmp_path, "device", "00000002--bbbbbbbbbb--0", ["rlog.zst"], 500)
  assert receiver.prune(str(tmp_path), 5, keep=str(cur), free=lambda _: 0) == 2
  assert not old.exists()
  assert (cur / "rlog.zst").exists()


def test_server_with_enough_space_deletes_nothing(tmp_path):
  seg = _srv_seg(tmp_path, "device", "00000001--aaaaaaaaaa--0", ["rlog.zst"], 1000)
  assert receiver.prune(str(tmp_path), 5, free=lambda _: 10) == 0
  assert (seg / "rlog.zst").exists()


def test_receiver_frees_space_instead_of_refusing(tmp_path, monkeypatch):
  old = _srv_seg(tmp_path, "caddy4maxi", "00000001--aaaaaaaaaa--0", ["rlog.zst"], 1000)
  state = {"free": 0}
  monkeypatch.setattr(receiver, "KEEP_FREE", 100)
  monkeypatch.setattr(receiver.shutil, "disk_usage", lambda p: type("U", (), {"free": state["free"]})())
  real_unlink = os.unlink

  def unlink(p):
    real_unlink(p)
    state["free"] = 10 ** 9
  monkeypatch.setattr(receiver.os, "unlink", unlink)
  data = b"hello"
  cmd = f"put 00000009--dddddddddd--0/qlog.zst {len(data)} {hashlib.sha256(data).hexdigest()}"
  assert receiver.receive(cmd, io.BytesIO(data), str(tmp_path / "device")) == "OK"
  assert not (old / "rlog.zst").exists()
  assert (tmp_path / "device" / "00000009--dddddddddd--0" / "qlog.zst").read_bytes() == data
