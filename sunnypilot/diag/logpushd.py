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
STATUS = DIAG / "logpush" / "status.json"
ICBM_DIR = DIAG / "icbm_log"
SOCKS_PORTS = range(10800, 10808)      # transport.TUNNEL_SOCKS_BASE + server index
SEGMENT = re.compile(r"\A[0-9a-f]{8}--[0-9a-f]{10}--\d{1,5}\Z")
FILES = ("rlog.zst", "qlog.zst")
VIDEO_FILES = ("fcamera.hevc", "ecamera.hevc", "dcamera.hevc", "qcamera.ts")   # sent after all logs, unless Off
MAX_TEMP_C = 85
MAX_LOAD1 = 7.5
IDLE_S = 60
ONROAD_IDLE_S = 120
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


def upload(base: list[str], rel: str, path: Path) -> bool:
  size, digest = path.stat().st_size, sha256_file(path)
  with open(path, "rb") as f:
    r = subprocess.run(["nice", "-n", "19", "ionice", "-c3", *base, f"put {rel} {size} {digest}"],
                       stdin=f, capture_output=True, timeout=SSH_TIMEOUT_S)
  return r.returncode == 0 and r.stdout.strip().endswith(b"OK")


def load_done() -> set[str]:
  try:
    return set(STATE.read_text().split())
  except OSError:
    return set()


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
  known_hosts = DIAG / "private" / "known_hosts_logpush"
  while True:
    onroad = params.get_bool("IsOnroad")
    pause = ONROAD_IDLE_S if onroad else IDLE_S
    if not CONFIG.exists() or not KEY.exists():
      time.sleep(300)
      continue
    mode = read_mode(params)
    if mode == OFF:
      write_status(state="off")
      time.sleep(IDLE_S)
      continue
    cfg = json.loads(CONFIG.read_text())
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    known_hosts.write_text(f"logpush-relay {cfg['host_key']}\n")
    busy = device_busy() if onroad else None
    if not has_default_route() or busy:
      write_status(state="waiting", reason=busy or "no_network")
      time.sleep(pause)
      continue
    done = load_done()
    todo = pending_files(REALDATA, ICBM_DIR, done, time.time(), video=sends_video(mode))  # noqa: TID251 -- matches icbm_logd file hours
    sent = failed = 0
    for rel, path in todo:
      if (onroad and device_busy()) or read_mode(params) != mode:
        break
      ok = False
      for base in routes(cfg, known_hosts):
        try:
          ok = upload(base, rel, path)
        except (OSError, subprocess.SubprocessError):
          ok = False
        if ok:
          break
      if not ok:
        failed += 1
        break
      STATE.parent.mkdir(parents=True, exist_ok=True)
      with open(STATE, "a") as f:
        f.write(rel + "\n")
      sent += 1
    write_status(state="idle" if not failed else "error", mode=mode, sent=sent, pending=len(todo) - sent, onroad=onroad)
    time.sleep(pause)


if __name__ == "__main__":
  if sys.argv[1:] == ["install-key"]:
    print(install_key())
  else:
    main()
