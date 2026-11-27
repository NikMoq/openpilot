#!/usr/bin/env python3
"""Virtual drive against the live Waze services using the production updater.

Drives a synthetic GPS trace (default: central Stuttgart) at a virtual speed,
ticking WazeCameraUpdater exactly as mapd does, and evaluates the driver warning
with speed_cameras.find_nearest_camera (the function OsmMapData uses). Network
work is real; time is virtual so scheduling matches a real drive.

Mobile reports (police posts, tripods) need a Waze RT guest session; the guest
registration is only performed with --mobile and is persisted in --state-dir so
repeated runs reuse it. --outage START:END makes every request fail between
those step indices to check cached data during a mobile-network drop.

Diagnostic tool only: never imported by mapd.
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from collections import Counter
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
for name, relative in [('openpilot', '.'), ('openpilot.sunnypilot', 'sunnypilot'), ('openpilot.sunnypilot.mapd', 'sunnypilot/mapd')]:
  if name not in sys.modules:
    module = ModuleType(name)
    module.__path__ = [str(ROOT / relative)]
    sys.modules[name] = module

from openpilot.sunnypilot.mapd.speed_cameras import CameraSpatialIndex, find_nearest_camera
from openpilot.sunnypilot.mapd.waze.backend import WazeBackend
from openpilot.sunnypilot.mapd.waze.transport import WazeTransport
from openpilot.sunnypilot.mapd.waze_updater import WazeCameraUpdater

# Pragsattel -> Heilbronner Str. (B27) -> Hauptbahnhof -> Neckartor (B14) ->
# Hauptstaetter Str. -> Marienplatz. Approximate public-road waypoints.
STUTTGART = [
  (48.8102, 9.1862), (48.8040, 9.1853), (48.7975, 9.1846), (48.7905, 9.1838), (48.7850, 9.1836),
  (48.7868, 9.1905), (48.7880, 9.1950), (48.7825, 9.1880), (48.7760, 9.1800), (48.7705, 9.1745),
  (48.7655, 9.1690),
]


class Params:
  def __init__(self):
    self.values = {}

  def put(self, key, value):
    self.values[key] = str(value)


def bearing(a, b):
  lat1, lat2 = math.radians(a[0]), math.radians(b[0])
  dlon = math.radians(b[1] - a[1])
  y = math.sin(dlon) * math.cos(lat2)
  x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
  return (math.degrees(math.atan2(y, x)) + 360) % 360


def distance(a, b):
  return math.hypot((b[0] - a[0]) * 111320, (b[1] - a[1]) * 111320 * math.cos(math.radians(a[0])))


def trace(waypoints, step_m):
  points = []
  for a, b in zip(waypoints, waypoints[1:], strict=False):
    count = max(1, round(distance(a, b) / step_m))
    heading = bearing(a, b)
    for index in range(count):
      f = index / count
      points.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, heading))
  points.append((*waypoints[-1], bearing(waypoints[-2], waypoints[-1])))
  return points


class FlakyTransport:
  def __init__(self):
    self.inner, self.offline, self.calls, self.failed = WazeTransport(), False, 0, 0

  def __call__(self, url, **kwargs):
    self.calls += 1
    if self.offline:
      self.failed += 1
      raise OSError('virtual mobile network outage')
    return self.inner(url, **kwargs)


def main():
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument('--state-dir', required=True, help='persistent Waze state (tiles, roads, guest session)')
  parser.add_argument('--mobile', action='store_true', help='include RT mobile reports (registers a Waze guest once)')
  parser.add_argument('--speed-kph', type=float, default=50.)
  parser.add_argument('--step-m', type=float, default=50.)
  parser.add_argument('--warning-m', type=float, default=300.)
  parser.add_argument('--outage', default='', help='START:END step indices with no network')
  args = parser.parse_args()

  outage = tuple(int(v) for v in args.outage.split(':')) if args.outage else None
  virtual = [1000.]
  transport = FlakyTransport()
  backend = WazeBackend(Path(args.state_dir) / 'private', transport=transport, monotonic=lambda: virtual[0])
  if not args.mobile:
    def no_mobile(*_args, **_kwargs):
      raise RuntimeError('mobile reports disabled for this run')
    backend.fetch_mobile = no_mobile
  params = Params()
  updater = WazeCameraUpdater(params, Path(args.state_dir), backend=backend, monotonic=lambda: virtual[0])

  points = trace(STUTTGART, args.step_m)
  step_s = args.step_m / (args.speed_kph / 3.6)
  warned, fetches, kinds_seen = {}, 0, Counter()
  started = time.monotonic()
  print(f'route: {len(points)} points, {len(points) * args.step_m / 1000:.1f} km, {step_s:.1f} s/step virtual')
  for index, (lat, lon, heading) in enumerate(points):
    transport.offline = outage is not None and outage[0] <= index < outage[1]
    if updater.tick(lat, lon, enabled=True, position_valid=True):
      fetches += 1
      updater._worker.join(240)
      offline = " (OFFLINE)" if transport.offline else ""
      error = params.values.get("SpeedCameraWazeError") or "-"
      print(f'[{index:4d}] fetch{offline}: {params.values.get("SpeedCameraWazeStatus")} | error={error}')
    cameras = updater.snapshot()
    kinds_seen.update({c.camera_type for c in cameras})
    match = find_nearest_camera(CameraSpatialIndex(cameras), lat, lon, heading_deg=heading, max_distance_m=args.warning_m)
    if match is not None:
      camera = match.camera
      key = camera.source_params.get('source_id', camera.source_id)
      if key not in warned:
        warned[key] = camera
        limit = f'{camera.speed_limit_kph:.0f} km/h' if camera.speed_limit_kph else 'no limit'
        control = "yes" if camera.allowed_auto_control else "no"
        offline = " (OFFLINE)" if transport.offline else ""
        print(f'[{index:4d}] WARNING {camera.camera_type} at {match.distance_m:.0f} m, {limit}, control={control}{offline}')
    virtual[0] += step_s

  final = updater.snapshot()
  print('\n=== summary ===')
  print(f'real time {time.monotonic() - started:.0f} s, fetches {fetches}, HTTP calls {transport.calls} (failed {transport.failed})')
  print(f'raw events: fixed={len(updater._events["fixed"])} mobile={len(updater._events["mobile"])}; cameras now {len(final)}')
  print('camera types seen:', dict(Counter(c.camera_type for c in final)))
  print('verified limits:', sum(c.allowed_auto_control for c in final))
  print(f'distinct warnings on route: {len(warned)}', dict(Counter(c.camera_type for c in warned.values())))
  print('status:', params.values.get('SpeedCameraWazeStatus'), '| error:', params.values.get('SpeedCameraWazeError') or '-')
  return 0 if warned else 1


if __name__ == '__main__':
  sys.exit(main())
