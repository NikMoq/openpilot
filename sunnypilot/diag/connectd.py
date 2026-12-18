#!/usr/bin/env python3
"""Our "comma Connect" on the device: drive statistics and the CONNECT side panel item, without comma's servers.

- The UI asks API_HOST for drive stats (/v1.1/devices/<id>/stats), the pairing/prime state
  (/v1.1/devices/<id>/) and Firehose stats. launch_openpilot.sh points API_HOST at this process
  (127.0.0.1:PORT), so the prebuilt UI shows our numbers with no change to its binary.
- Drive stats are counted on the device from each closed segment's qlog (speed integrated over time,
  wall time from the log) and kept in /data/diag/drivestats.json, so "all time" outlives the segments
  the stock deleter removes. "Past week" = routes that started in the last 7 days.
- The CONNECT item in the side panel shows LastAthenaPingTime (athenad is gone): it is set while our own
  server channel (diagd, status.json) is connected and removed when it is not.
Costs little: nice 19, one qlog (~0.3 MB) parsed per minute of driving.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from openpilot.sunnypilot.diag import logpushd

PORT = 8781
DIAG = Path(os.environ.get("CONNECTD_DIAG_DIR", "/data/diag"))
STATS = DIAG / "drivestats.json"
STATUS = DIAG / "status.json"
MILE_M = 1609.344
WEEK_S = 7 * 24 * 3600
MOVING_M = 100            # a route counts as a drive once it covered this much
PING_FRESH_S = 90         # diagd rewrites status.json while it runs
SCAN_S = 60

_lock = threading.Lock()


# ---------------------------------------------------------------- statistics

def segment_stats(qlog: Path) -> dict | None:
  """{"start": wall s, "minutes", "meters"} of one segment, from its qlog; None if it has no drive data."""
  import zstandard
  from cereal import log
  with open(qlog, "rb") as f:
    raw = zstandard.ZstdDecompressor().stream_reader(f).read()
  wall_off = None
  first = last = prev_t = None
  meters = 0.0
  for e in log.Event.read_multiple_bytes(raw):
    w = e.which()
    t = e.logMonoTime / 1e9
    if wall_off is None:
      if w == "clocks" and e.clocks.wallTimeNanos > 1.7e18:
        wall_off = e.clocks.wallTimeNanos / 1e9 - t
      elif w in ("gpsLocationExternal", "gpsLocation") and getattr(e, w).unixTimestampMillis > 1.7e12:
        wall_off = getattr(e, w).unixTimestampMillis / 1e3 - t
    if w == "carState":
      v = max(0.0, e.carState.vEgo)
      if prev_t is not None and 0 < t - prev_t < 2.0:
        meters += v * (t - prev_t)
      prev_t = t
      first = t if first is None else first
      last = t
  if first is None:
    return None
  start = (first + wall_off) if wall_off is not None else os.path.getmtime(qlog) - (last - first)
  return {"start": round(start), "minutes": round((last - first) / 60, 3), "meters": round(meters, 1)}


def load(path: Path = STATS) -> dict:
  try:
    data = json.loads(path.read_text())
    if isinstance(data.get("routes"), dict) and isinstance(data.get("segments"), list):
      return data
  except (OSError, ValueError, AttributeError):
    pass
  return {"routes": {}, "segments": []}


def save(data: dict, path: Path = STATS) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  tmp = path.with_suffix(".tmp")
  tmp.write_text(json.dumps(data, separators=(",", ":")))
  os.replace(tmp, path)


def add_segment(data: dict, route: str, seg: str, st: dict) -> None:
  r = data["routes"].setdefault(route, {"start": st["start"], "minutes": 0.0, "meters": 0.0})
  r["start"] = min(r["start"], st["start"])
  r["minutes"] = round(r["minutes"] + st["minutes"], 3)
  r["meters"] = round(r["meters"] + st["meters"], 1)
  data["segments"].append(seg)


def summary(data: dict, now: float) -> dict:
  def total(routes):
    drives = [r for r in routes if r["meters"] >= MOVING_M]
    return {"routes": len(drives), "distance": round(sum(r["meters"] for r in drives) / MILE_M, 2),
            "minutes": round(sum(r["minutes"] for r in drives), 1)}
  routes = list(data["routes"].values())
  return {"all": total(routes), "week": total([r for r in routes if now - r["start"] <= WEEK_S])}


def scan(realdata: Path, path: Path = STATS) -> int:
  """Count every closed segment not counted yet; returns how many were added."""
  with _lock:
    data = load(path)
  seen = set(data["segments"])
  added = 0
  for seg in logpushd.closed_segments(realdata):
    if seg.name in seen or not (seg / "qlog.zst").is_file():
      continue
    try:
      st = segment_stats(seg / "qlog.zst")
    except Exception:          # a damaged log must not stop the count: mark it and go on
      st = None
    with _lock:
      data = load(path)
      if st is not None:
        add_segment(data, seg.name.rsplit("--", 1)[0], seg.name, st)
      else:
        data["segments"].append(seg.name)
      save(data, path)
    added += 1
  return added


# ---------------------------------------------------------------- CONNECT item

def channel_online(status: Path = STATUS, now: float | None = None) -> bool:
  now = time.time() if now is None else now  # noqa: TID251 -- compared with diagd's wall-clock stamp
  try:
    s = json.loads(status.read_text())
  except (OSError, ValueError):
    return False
  return s.get("state") == "connected" and now - float(s.get("updated_at", 0)) < PING_FRESH_S


def update_ping(params, online: bool) -> None:
  if online:
    params.put("LastAthenaPingTime", time.clock_gettime_ns(time.CLOCK_BOOTTIME))
  else:
    params.remove("LastAthenaPingTime")


# ---------------------------------------------------------------- local API for the UI

ROUTES = (
  (re.compile(r"\A/v1\.1/devices/[^/]+/stats\Z"), lambda: summary(load(), time.time())),  # noqa: TID251
  (re.compile(r"\A/v1\.1/devices/[^/]+/\Z"), lambda: {"is_paired": True, "prime_type": 0}),
  (re.compile(r"\A/v1/devices/[^/]+/firehose_stats\Z"), lambda: {"firehose": 0}),
)


def answer(path: str) -> dict | None:
  path = path.split("?", 1)[0]
  for rx, fn in ROUTES:
    if rx.match(path):
      with _lock:
        return fn()
  return None


class Handler(BaseHTTPRequestHandler):
  def do_GET(self):
    body = answer(self.path)
    data = json.dumps(body if body is not None else {"error": "not found"}).encode()
    self.send_response(200 if body is not None else 404)
    self.send_header("Content-Type", "application/json")
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def log_message(self, *args):
    pass


def serve() -> ThreadingHTTPServer:
  httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
  threading.Thread(target=httpd.serve_forever, daemon=True).start()
  return httpd


def main() -> None:
  try:
    os.nice(19)
  except OSError:
    pass
  from openpilot.common.params import Params
  params = Params()
  serve()
  last_scan = 0.0
  while True:
    try:
      update_ping(params, channel_online())
      if time.monotonic() - last_scan > SCAN_S:   # also while driving: a qlog a minute, nice 19
        scan(logpushd.REALDATA)
        last_scan = time.monotonic()
    except Exception:  # keep serving the UI whatever happens in one pass
      pass
    time.sleep(10)


if __name__ == "__main__":
  main()
