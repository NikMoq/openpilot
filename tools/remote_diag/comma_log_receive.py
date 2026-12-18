#!/usr/bin/env python3
"""Server side of sunnypilot/diag/logpushd.py: the forced command of the receive-only account.

  authorized_keys: restrict,command="/usr/local/bin/comma-log-receive" ssh-ed25519 AAAA... comma-logpush

Accepts exactly `put <segment>/<rlog|qlog>.zst|<f|e|d>camera.hevc|qcamera.ts|icbm_log/<file>.csv <size> <sha256>` with the file on
stdin. Writes to a temp file next to the target, keeps it only if size and sha256 match, then prints
OK. Anything else (other paths, .., options, other commands) is refused. Keeps 2 GB free on the disk.
"""
import hashlib
import os
import re
import shutil
import sys

ROOT = os.environ.get("COMMA_LOG_ROOT", "/srv/comma-logs/device")
REL = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}--\d{1,5}/((rlog|qlog)\.zst|[fed]camera\.hevc|qcamera\.ts)" +
                 r"|icbm_log/icbm_\d{8}_\d{2}\.csv")
MAX_FILE = 200 * 1024 * 1024
KEEP_FREE = 2 * 1024 ** 3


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
  print(receive(os.environ.get("SSH_ORIGINAL_COMMAND", ""), sys.stdin.buffer))
