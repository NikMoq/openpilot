"""When space runs out: segments already on the server first, then unsent video, unsent logs last.

18.12.2026: video filled the disk and the stock deleter removed 35 minutes of drive logs never sent."""
import os
import time
from pathlib import Path

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from openpilot.sunnypilot.diag import space

ROOT = Path(__file__).resolve().parents[2]
ALL = ("rlog.zst", "qlog.zst", "fcamera.hevc", "ecamera.hevc", "qcamera.ts")


def _seg(rd, name, files=ALL, age=600):
  d = rd / name
  d.mkdir(parents=True)
  for f in files:
    (d / f).write_bytes(b"x")
  t = time.time() - age  # noqa: TID251
  for p in (d, *d.iterdir()):
    os.utime(p, (t, t))
  return d


def test_sent_segments_go_first_then_video_and_unsent_logs_stay(tmp_path):
  rd = tmp_path / "realdata"
  a = _seg(rd, "00000010--8ef75fc22e--1", age=900)
  b = _seg(rd, "00000010--8ef75fc22e--2", age=800)
  _seg(rd, "00000010--8ef75fc22e--3", age=0)                       # newest: still being written, never touched
  done = {f"{b.name}/{n}" for n in ALL}                            # the later one is fully on the server
  assert space.pick(rd, done) == ("sent", [b])
  assert space.pick(rd, {f"{a.name}/rlog.zst", f"{a.name}/qlog.zst"}) == \
    ("video", [a / n for n in ("fcamera.hevc", "ecamera.hevc", "qcamera.ts")])  # logs sent, video not: video goes


def test_without_video_or_sent_segments_the_stock_order_decides(tmp_path):
  rd = tmp_path / "realdata"
  _seg(rd, "00000010--8ef75fc22e--1", files=("rlog.zst", "qlog.zst"))
  _seg(rd, "00000010--8ef75fc22e--2", files=("rlog.zst", "qlog.zst"), age=0)
  assert space.pick(rd, set()) is None


def test_free_space_step_deletes_video_and_keeps_the_logs(tmp_path, monkeypatch):
  rd = tmp_path / "realdata"
  a = _seg(rd, "00000010--8ef75fc22e--1")
  _seg(rd, "00000010--8ef75fc22e--2", age=0)
  monkeypatch.setattr(space.logpushd, "load_done", lambda: set())
  assert space.free_space_step(rd)
  assert sorted(p.name for p in a.iterdir()) == ["qlog.zst", "rlog.zst"]
  assert not space.free_space_step(rd)                             # only logs left: stock deleter's turn


def test_deleter_asks_us_first_and_falls_back_to_the_stock_order():
  src = (ROOT / "system/loggerd/deleter.py").read_text(encoding="utf-8")
  i = src.index("if out_of_percent or out_of_bytes:")
  ours, stock = src.index("space.free_space_step(", i), src.index("dirs = listdir_by_creation(Paths.log_root())", i)
  assert ours < stock and "except Exception:" in src[ours:stock]
