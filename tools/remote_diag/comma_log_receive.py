#!/usr/bin/env python3
"""Server side of sunnypilot/diag/logpushd.py: the forced command of the receive-only account.

  sshd: Match User commalogs / ForceCommand /usr/local/bin/comma-log-receive / ExposeAuthInfo yes
  authorized_keys: restrict,command="/usr/local/bin/comma-log-receive" ssh-ed25519 AAAA... comma-logpush

Several cars: each comma has its own key. /etc/comma-logs/devices maps a key to a car name
(`<name> ssh-ed25519 AAAA...`, one per line; tools/remote_diag/logserver_add_device.sh adds one,
installed as /usr/local/sbin/comma-log-add-device) and
its files go to /srv/comma-logs/<name>. A key that is not listed (the first car) keeps the original
folder /srv/comma-logs/device. sshd names the key used in the file $SSH_USER_AUTH (ExposeAuthInfo).

Accepts exactly `put <segment>/<rlog|qlog>.zst|<f|e|d>camera.hevc|qcamera.ts|icbm_log/<file>.csv <size> <sha256>` with the file on
stdin. Writes to a temp file next to the target, keeps it only if size and sha256 match, then prints
OK. Anything else (other paths, .., options, other commands) is refused. Keeps 2 GB free on the disk:
when space runs short it deletes the oldest segments of all cars, so new logs always get in.
"""
import hashlib
import os
import re
import shutil
import sys

BASE = os.environ.get("COMMA_LOG_BASE", "/srv/comma-logs")
ROOT = os.path.join(BASE, "device")
DEVICES = os.environ.get("COMMA_LOG_DEVICES", "/etc/comma-logs/devices")
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
REL = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}--\d{1,5}/((rlog|qlog)\.zst|[fed]camera\.hevc|qcamera\.ts)" +
                 r"|icbm_log/icbm_\d{8}_\d{2}\.csv")
SEGMENT = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}--\d{1,5}")
MAX_FILE = 200 * 1024 * 1024
KEEP_FREE = 2 * 1024 ** 3
PRUNE_SLACK = 1024 ** 3               # free a bit more than needed, so pruning does not run on every file


def _key(words: list[str]) -> tuple[str, str] | None:
  """(type, base64) of the first ssh public key among the words."""
  for i, w in enumerate(words[:-1]):
    if w.startswith(("ssh-", "ecdsa-", "sk-")):
      return w, words[i + 1]
  return None


def device_root(auth_info: str | None, devices: str = DEVICES, base: str = BASE) -> str:
  """Folder of the car whose key logged in; the original folder for an unlisted key or any doubt."""
  default = os.path.join(base, "device")
  try:
    with open(auth_info) as f:            # "publickey ssh-ed25519 AAAA..." (ExposeAuthInfo)
      used = _key(f.read().split())
    with open(devices) as f:
      lines = f.read().splitlines()
  except (OSError, TypeError):
    return default
  if used is None:
    return default
  for line in lines:
    words = line.split()
    if len(words) >= 3 and NAME.fullmatch(words[0]) and words[0] != "device" and _key(words[1:]) == used:
      return os.path.join(base, words[0])
  return default


def _segment_files(base: str) -> list[tuple[float, str, str]]:
  """(segment mtime, segment dir, file) of every segment file of every car under base."""
  out = []
  try:
    cars = os.listdir(base)
  except OSError:
    return out
  for car in cars:
    car_dir = os.path.join(base, car)
    try:
      segments = os.listdir(car_dir)
    except OSError:
      continue
    for seg in segments:
      if not SEGMENT.fullmatch(seg):
        continue
      seg_dir = os.path.join(car_dir, seg)
      try:
        mtime = os.stat(seg_dir).st_mtime
        names = os.listdir(seg_dir)
      except OSError:
        continue
      out.extend((mtime, seg_dir, os.path.join(seg_dir, n)) for n in names)
  return out


def prune(base: str, want_free: int, keep: str = "", free=lambda p: shutil.disk_usage(p).free) -> int:
  """Delete the oldest segments of all cars, whole, until want_free bytes are free. The segment being
  received (keep) is never touched. Returns the number of files deleted."""
  if free(base) >= want_free:
    return 0
  keep = os.path.normpath(keep) if keep else ""
  deleted = 0
  for _, seg_dir, path in sorted(_segment_files(base)):
    if os.path.normpath(seg_dir) == keep:
      continue
    try:
      os.unlink(path)
      deleted += 1
    except OSError:
      continue
    try:
      os.rmdir(seg_dir)                     # only when it is empty
    except OSError:
      pass
    if free(base) >= want_free:
      return deleted
  return deleted


def receive(command: str, stream, root: str = ROOT) -> str:
  parts = command.split()
  if (len(parts) != 4 or parts[0] != "put" or not REL.fullmatch(parts[1]) or not parts[2].isdigit()
      or not re.fullmatch(r"[0-9a-f]{64}", parts[3])):
    return "ERR bad request"
  rel, size, digest = parts[1], int(parts[2]), parts[3]
  if size > MAX_FILE:
    return "ERR too large"
  os.makedirs(root, exist_ok=True)
  if shutil.disk_usage(root).free < KEEP_FREE + size:
    prune(os.path.dirname(os.path.normpath(root)), KEEP_FREE + size + PRUNE_SLACK,
          keep=os.path.join(root, rel.split("/")[0]))
  if shutil.disk_usage(root).free < KEEP_FREE + size:
    return "ERR disk full"
  dst = os.path.join(root, rel)
  os.makedirs(os.path.dirname(dst), exist_ok=True)
  tmp = dst + ".part"
  h, n = hashlib.sha256(), 0
  with open(tmp, "wb") as f:
    while n <= size:
      block = stream.read(1 << 20)
      if not block:
        break
      h.update(block)
      n += len(block)
      f.write(block)
  if n != size or h.hexdigest() != digest:
    os.unlink(tmp)
    return f"ERR mismatch {n}/{size}"
  os.replace(tmp, dst)
  return "OK"


if __name__ == "__main__":
  root = os.environ.get("COMMA_LOG_ROOT") or device_root(os.environ.get("SSH_USER_AUTH"))
  print(receive(os.environ.get("SSH_ORIGINAL_COMMAND", ""), sys.stdin.buffer, root))
