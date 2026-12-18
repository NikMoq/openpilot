#!/usr/bin/env python3
"""Push closed drive logs from the comma to the owner's server, by the comma itself.

The "Logs to server" switch (LogPushMode, see logpush_mode.py) picks off / logs / logs + video;
video (fcamera/ecamera/dcamera.hevc, qcamera.ts) goes after all logs. "Logs + video" only decides
whether video is RECORDED: video already on the comma goes up in "Logs" mode too (it was recorded on
purpose, and the stock deleter would otherwise drop it unseen); only "Off" stops everything.
Uploads rlog.zst/qlog.zst of every CLOSED segment (never the one loggerd is writing) and finished
ICBM status files, oldest first, to a dedicated receive-only account on the server. Each file goes
up with its size and sha256; the server writes it to a temp name, checks both and only then keeps it,
so a dropped connection leaves nothing half-written and the file is simply sent again. Nothing is
ever deleted on the comma (the stock deleter still owns disk space).

Off unless /data/diag/logpush.json exists ({"host", "port", "user", "host_key"}); the key is
/data/diag/private/logpush_ed25519 (made by install_key()). Costs little: nice 19 / idle I/O, one
ssh per file, waits while the device is hot or busy, needs a default route. The connection is
direct first, then through a running diag VPN helper's local SOCKS port (same path as diag).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from openpilot.sunnypilot.diag.logpush_mode import OFF, read_mode

DIAG = Path(os.environ.get("LOGPUSH_DIAG_DIR", "/data/diag"))
REALDATA = Path(os.environ.get("LOGPUSH_REALDATA", "/data/media/0/realdata"))
CONFIG = DIAG / "logpush.json"
KEY = DIAG / "private" / "logpush_ed25519"
STATE = DIAG / "logpush" / "uploaded.txt"
SKIPPED = DIAG / "logpush" / "skipped.txt"   # files the server refused for good: never retried
STATUS = DIAG / "logpush" / "status.json"
ICBM_DIR = DIAG / "icbm_log"
SOCKS_PORTS = range(10800, 10808)      # transport.TUNNEL_SOCKS_BASE + server index
SEGMENT = re.compile(r"\A[0-9a-f]{8}--[0-9a-f]{10}--\d{1,5}\Z")
FILES = ("rlog.zst", "qlog.zst")
VIDEO_FILES = ("fcamera.hevc", "ecamera.hevc", "dcamera.hevc", "qcamera.ts")   # sent after all logs, unless Off
MAX_TEMP_C = 85
MAX_LOAD1 = 12.0              # onroad only. A driving comma sits at load 7-9 on 8 cores; 7.5 meant nothing went up
                             # during a drive (18.12.2026). nice 19 + idle I/O never takes CPU from the SCHED_FIFO
                             # control processes, so only a really overloaded device (or heat) holds the upload.
IDLE_S = 60
ONROAD_IDLE_S = 120
RETRY_S = 30                 # after a failed send (no network yet after boot, server unreachable)
SSH_TIMEOUT_S = 900
SETTLE_S = 120               # newest segment untouched this long = loggerd has finished it


def remote_path(rel: str) -> bool:
  return bool(re.fullmatch(r"[0-9a-f]{8}--[0-9a-f]{10}--\d{1,5}/((rlog|qlog)\.zst|[fed]camera\.hevc|qcamera\.ts)" +
                           r"|icbm_log/icbm_\d{8}_\d{2}\.csv", rel))


def _last_write(seg: Path) -> float:
  return max([seg.stat().st_mtime] + [f.stat().st_mtime for f in seg.iterdir() if f.is_file()])


def _being_written(lock: Path, now: float) -> bool:
  """X.lock means X is open, unless X has been quiet for SETTLE_S: encoderd stopped by the switch (or a
  reboot mid-drive) leaves its locks behind forever, and the segment's logs must still go up.
  X is the lock name without ".lock" plus any suffix: rlog.lock guards rlog.zst, fcamera.hevc.lock fcamera.hevc."""
  stem = lock.name[:-len(".lock")]
  try:
    data = [f for f in lock.parent.iterdir() if f.name.startswith(stem) and not f.name.endswith(".lock")]
    newest = max((f.stat().st_mtime for f in data), default=lock.stat().st_mtime)
  except OSError:
    return True
  return now - newest < SETTLE_S


def closed_segments(realdata: Path, now: float | None = None) -> list[Path]:
  """Segment folders loggerd has finished: no file still being written behind a *.lock, and the newest
  one only once it has been quiet for SETTLE_S (otherwise the last minute of every drive waited for the
  next drive)."""
  now = time.time() if now is None else now  # noqa: TID251 -- compared with file mtimes
  segs = [p for p in realdata.iterdir() if p.is_dir() and SEGMENT.match(p.name)] if realdata.is_dir() else []
  segs.sort(key=lambda p: (p.name.rsplit("--", 1)[0], int(p.name.rsplit("--", 1)[1])))
  newest = max(segs, key=lambda p: p.stat().st_mtime, default=None)
  return [p for p in segs if not any(_being_written(lk, now) for lk in p.glob("*.lock"))
          and (p is not newest or now - _last_write(p) >= SETTLE_S)]


def pending_files(realdata: Path, icbm_dir: Path, done: set[str], now: float, video: bool = False) -> list[tuple[str, Path]]:
  """Logs of closed segments, then finished ICBM files, then (video=True) camera files of closed segments."""
  segs = closed_segments(realdata, now)

  def seg_files(names):
    return [(f"{seg.name}/{name}", seg / name) for seg in segs for name in names
            if f"{seg.name}/{name}" not in done and (seg / name).is_file()]

  out = seg_files(FILES)
  current_hour = time.strftime("icbm_%Y%m%d_%H.csv", time.gmtime(now))
  if icbm_dir.is_dir():
    for f in sorted(icbm_dir.glob("icbm_*.csv")):
      rel = f"icbm_log/{f.name}"
      if f.name != current_hour and rel not in done:
        out.append((rel, f))
  if video:
    out += seg_files(VIDEO_FILES)
  return out


def sha256_file(path: Path) -> str:
  h = hashlib.sha256()
  with open(path, "rb") as f:
    for block in iter(lambda: f.read(1 << 20), b""):
      h.update(block)
  return h.hexdigest()


def ssh_base(cfg: dict, known_hosts: Path, proxy_port: int | None) -> list[str]:
  cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15",
         "-o", "ServerAliveCountMax=4", "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
         "-o", "GlobalKnownHostsFile=/dev/null", "-o", "HostKeyAlias=logpush-relay", "-o", "IdentitiesOnly=yes",
         "-o", "PasswordAuthentication=no", "-o", "ControlMaster=no", "-i", str(KEY), "-p", str(cfg.get("port", 22))]
  if proxy_port is not None:
    socks_connect = Path(__file__).with_name("socks_connect.py")
    cmd += ["-o", f"ProxyCommand={sys.executable} {socks_connect} 127.0.0.1 {proxy_port} %h %p"]
  return cmd + [f"{cfg['user']}@{cfg['host']}"]


def listening(port: int) -> bool:
  with socket.socket() as s:
    s.settimeout(0.3)
    return s.connect_ex(("127.0.0.1", port)) == 0


def routes(cfg: dict, known_hosts: Path) -> list[list[str]]:
  return [ssh_base(cfg, known_hosts, None)] + [ssh_base(cfg, known_hosts, p) for p in SOCKS_PORTS if listening(p)]


def has_default_route() -> bool:
  try:
    lines = Path("/proc/net/route").read_text().splitlines()[1:]
  except OSError:
    return True
  return any(len(c) > 2 and c[1] == "00000000" for c in (line.split() for line in lines))


def device_busy() -> str | None:
  t = 0
  for z in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
    try:
      t = max(t, int(z.read_text()))
    except (OSError, ValueError):
      pass
  t = t / 1000 if t > 1000 else t
  if t >= MAX_TEMP_C:
    return f"hot {t:.0f}C"
  try:
    load1 = float(Path("/proc/loadavg").read_text().split()[0])
  except (OSError, ValueError, IndexError):
    load1 = 0
  return f"load {load1}" if load1 >= MAX_LOAD1 else None


PERMANENT = (b"ERR bad request", b"ERR too large")   # the server will never take this file: skip it


def upload_result(base: list[str], rel: str, path: Path) -> str:
  """"ok", "rejected" (the server refuses this file for good) or "failed" (network, server busy or full,
  file changed while sent: try again later)."""
  size, digest = path.stat().st_size, sha256_file(path)
  with open(path, "rb") as f:
    r = subprocess.run(["nice", "-n", "19", "ionice", "-c3", *base, f"put {rel} {size} {digest}"],
                       stdin=f, capture_output=True, timeout=SSH_TIMEOUT_S)
  out = r.stdout.strip()
  if r.returncode == 0 and out.endswith(b"OK"):
    return "ok"
  return "rejected" if any(out.endswith(p) for p in PERMANENT) else "failed"


def upload(base: list[str], rel: str, path: Path) -> bool:
  return upload_result(base, rel, path) == "ok"


def load_done() -> set[str]:
  done: set[str] = set()
  for f in (STATE, SKIPPED):
    try:
      done |= set(f.read_text().split())
    except OSError:
      pass
  return done


def mark(f: Path, rel: str) -> None:
  f.parent.mkdir(parents=True, exist_ok=True)
  with open(f, "a") as out:
    out.write(rel + "\n")


def sends_video(mode: int) -> bool:
  """Video already recorded goes up in every mode but Off: the switch decides what is recorded."""
  return mode != OFF


def write_status(**kw) -> None:
  STATUS.parent.mkdir(parents=True, exist_ok=True)
  tmp = STATUS.with_suffix(".tmp")
  tmp.write_text(json.dumps({"time": int(time.time()), **kw}))  # noqa: TID251 -- wall clock for the status file
  os.replace(tmp, STATUS)


def install_key() -> str:
  """Create the device key once; returns the public key line to authorize on the server."""
  KEY.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  if not KEY.exists():
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "comma-logpush", "-f", str(KEY)],
                   check=True, timeout=30, stdin=subprocess.DEVNULL)
    KEY.chmod(0o600)
  return KEY.with_suffix(".pub").read_text().strip()


def main() -> None:
  try:
    os.nice(19)
  except OSError:
    pass
  from openpilot.common.params import Params
  params = Params()
  # The manager starts an always_run process once and does not restart it if it dies, so nothing may
  # end this loop: any unexpected error (a segment deleted under us, a broken config, a full disk)
  # is reported in status.json and the next pass simply tries again.
  while True:
    try:
      pause = push_pass(params)
    except Exception as e:  # see above: the loop must survive anything
      try:
        write_status(state="error", reason=f"{type(e).__name__}: {e}"[:200])
      except Exception:
        pass
      pause = RETRY_S
    time.sleep(pause)


def push_pass(params, upload_fn=None) -> float:
  """One pass over the queue; returns how long to wait before the next one."""
  upload_fn = upload_fn or upload_result
  known_hosts = DIAG / "private" / "known_hosts_logpush"
  onroad = params.get_bool("IsOnroad")
  pause = ONROAD_IDLE_S if onroad else IDLE_S
  if not CONFIG.exists() or not KEY.exists():
    return 300
  mode = read_mode(params)
  if mode == OFF:
    write_status(state="off")
    return IDLE_S
  cfg = json.loads(CONFIG.read_text())
  known_hosts.parent.mkdir(parents=True, exist_ok=True)
  known_hosts.write_text(f"logpush-relay {cfg['host_key']}\n")
  busy = device_busy() if onroad else None
  if not has_default_route() or busy:
    write_status(state="waiting", reason=busy or "no_network")
    return pause
  done = load_done()
  # Video waits for the parking: ~160 MB/min would fill the mobile link and heat the device while driving.
  todo = pending_files(REALDATA, ICBM_DIR, done, time.time(), video=sends_video(mode) and not onroad)  # noqa: TID251 -- matches icbm_logd file hours
  sent = skipped = failed = 0
  for rel, path in todo:
    if (onroad and device_busy()) or read_mode(params) != mode:
      break
    if not path.is_file():           # the stock deleter took it meanwhile: nothing to send
      continue
    result = "failed"
    for base in routes(cfg, known_hosts):
      try:
        result = upload_fn(base, rel, path)
      except (OSError, subprocess.SubprocessError):
        result = "failed"
      if result != "failed":
        break
    if result == "ok":
      mark(STATE, rel)
      sent += 1
    elif result == "rejected":       # never accepted: do not let it block everything behind it
      mark(SKIPPED, rel)
      skipped += 1
    else:
      failed += 1
      break
  write_status(state="idle" if not failed else "error", mode=mode, sent=sent, skipped=skipped,
               pending=len(todo) - sent - skipped, onroad=onroad)
  return RETRY_S if failed else pause


if __name__ == "__main__":
  if sys.argv[1:] == ["install-key"]:
    print(install_key())
  else:
    main()
