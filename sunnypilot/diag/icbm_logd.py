#!/usr/bin/env python3
"""ICBM side-channel recorder: what the prebuilt loggerd cannot log.

The shipped loggerd binary was built before customReserved10/11 existed, so the Panda ICBM status
(customReserved11, pandad) and the button requests (customReserved10, card) never reach the rlog.
This process records only those two, to /data/diag/icbm_log/icbm_YYYYmmdd_HH.csv: one row when any
field changes and at least once per second while a status flows. It subscribes to nothing else
(carState has no free msgq reader slot), runs niced, and keeps the folder under MAX_DIR_BYTES.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

LOG_DIR = Path(os.environ.get("ICBM_LOG_DIR", "/data/diag/icbm_log"))
MAX_DIR_BYTES = 64 * 1024 * 1024
HEARTBEAT_S = 1.0
HEADER = ("wall_iso,mono_ns,kind,signatureMatched,protocolValid,pandaCount,state,button,reason," +
          "requestId,txCounter,statusMonoTimeNs,cmd_requestId,cmd_button,cmd_valid,msg_valid,cmd_holdTenMs\n")


def status_row(wall: float, mono: int, s, valid: bool) -> str:
  return (f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(wall))}.{int(wall % 1 * 1000):03d}Z,{mono},status," +
          f"{int(s.signatureMatched)},{int(s.protocolValid)},{s.pandaCount},{s.state},{s.button},{s.reason}," +
          f"{s.requestId},{s.txCounter},{s.statusMonoTimeNs},,,,{int(valid)},\n")


def command_row(wall: float, mono: int, c, valid: bool) -> str:
  return (f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(wall))}.{int(wall % 1 * 1000):03d}Z,{mono},command," +
          f",,,,,,,,,{c.requestId},{c.button},{int(c.valid)},{int(valid)},{getattr(c, 'holdTenMs', 0)}\n")


def status_key(s, valid: bool) -> tuple:
  return (s.signatureMatched, s.protocolValid, s.pandaCount, s.state, s.button, s.reason, s.requestId, s.txCounter, valid)


def command_key(c, valid: bool) -> tuple:
  return (c.requestId, c.button, getattr(c, "holdTenMs", 0), c.valid, valid)


def trim_dir(path: Path, max_bytes: int = MAX_DIR_BYTES) -> None:
  files = sorted(path.glob("icbm_*.csv"))  # names are UTC hours: oldest first
  total = sum(p.stat().st_size for p in files)
  while files and total > max_bytes:
    oldest = files.pop(0)
    total -= oldest.stat().st_size
    oldest.unlink(missing_ok=True)


class Writer:
  def __init__(self, path: Path):
    self.dir = path
    self.dir.mkdir(parents=True, exist_ok=True)
    self.name = None
    self.f = None

  def write(self, wall: float, row: str) -> None:
    name = time.strftime("icbm_%Y%m%d_%H.csv", time.gmtime(wall))
    if name != self.name:
      if self.f:
        self.f.close()
      p = self.dir / name
      new = not p.exists()
      self.f = open(p, "a", buffering=1)
      if new:
        self.f.write(HEADER)
      self.name = name
      trim_dir(self.dir)
    self.f.write(row)


def main() -> None:
  try:
    os.nice(10)
  except OSError:
    pass
  import cereal.messaging as messaging
  sm = messaging.SubMaster(["customReserved11", "customReserved10"])
  w = Writer(LOG_DIR)
  last_s = last_c = None
  last_beat = 0.0
  while True:
    sm.update(1000)
    now = time.time()  # noqa: TID251 -- wall clock is what the rows and file names record
    if sm.updated["customReserved11"]:
      s, v = sm["customReserved11"], sm.valid["customReserved11"]
      k = status_key(s, v)
      if k != last_s or now - last_beat >= HEARTBEAT_S:
        w.write(now, status_row(now, sm.logMonoTime["customReserved11"], s, v))
        last_s, last_beat = k, now
    if sm.updated["customReserved10"]:
      c, v = sm["customReserved10"], sm.valid["customReserved10"]
      k = command_key(c, v)
      if k != last_c:
        w.write(now, command_row(now, sm.logMonoTime["customReserved10"], c, v))
        last_c = k


if __name__ == "__main__":
  main()
