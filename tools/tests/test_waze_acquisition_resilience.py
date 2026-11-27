"""Waze acquisition under lossy mobile networks: partial coverage, retained evidence, pacing."""
import struct
from types import SimpleNamespace as NS
from urllib.parse import parse_qs, urlparse

import pytest

from test_waze_backend import TileServer, tile_payload
from test_waze_enrichment import report
from test_waze_policy import event, NOW
from test_waze_roads import NOW_MS, body
from test_waze_updater import Backend, Params, refresh
from openpilot.sunnypilot.mapd import camera_provider_roads
from openpilot.sunnypilot.mapd.waze import tiles
from openpilot.sunnypilot.mapd.waze.backend import ROAD_LOOKUP_UNAVAILABLE, WazeBackend
from openpilot.sunnypilot.mapd.waze.roads import CACHE_REFRESH_MARGIN_MS, CACHE_TTL_MS, WazeRoadClient
from openpilot.sunnypilot.mapd.waze.tiles import FixedTileClient, covering_tiles
from openpilot.sunnypilot.mapd.waze_policy import events_to_cameras
from openpilot.sunnypilot.mapd.waze_updater import WazeCameraUpdater, _carry_road_evidence

LAT, LON = 52.525152, 13.420412


def ids():
  return covering_tiles(LAT, LON, 500)


class FlakyTiles(TileServer):
  """One tile per request (BATCH_SIZE=1); the listed tiles fail."""
  def __init__(self, failing=(), corrupt=()):
    super().__init__()
    self.failing, self.corrupt = set(failing), set(corrupt)

  def __call__(self, url, **kwargs):
    self.calls.append((url, kwargs))
    params = parse_qs(urlparse(url).query)
    batch = [int(params[f"t{index}"][0]) for index in range(int(params["num"][0]))]
    if self.fail or self.failing.intersection(batch):
      raise OSError("synthetic mobile network drop")
    out = b"...." + struct.pack(">I", len(batch))
    for identifier in batch:
      # A corrupt tile keeps valid framing but embeds another tile identity.
      payload = tile_payload(identifier + 1 if identifier in self.corrupt else identifier, identifier == 348170252)
      out += struct.pack(">III", identifier, 0, len(payload)) + payload
    return out


def test_one_lost_batch_keeps_the_verified_tiles(tmp_path, monkeypatch):
  monkeypatch.setattr(tiles, "BATCH_SIZE", 1)
  lost = [identifier for identifier in ids() if identifier != 348170252][0]
  result = FixedTileClient(tmp_path, FlakyTiles(failing=[lost]), lambda: NOW).fetch(LAT, LON, 500)
  assert result["loaded_tiles"] == result["requested_tiles"] - 1 and not result["complete"]
  assert lost not in result["loaded_tile_ids"] and 348170252 in result["loaded_tile_ids"]
  assert [e["tile_id"] for e in result["events"]] == [348170252]
  assert not (tmp_path / f"row_{lost}.wdf").exists()


def test_corrupt_tile_is_rejected_alone_and_never_cached(tmp_path):
  bad = [identifier for identifier in ids() if identifier != 348170252][0]
  result = FixedTileClient(tmp_path, FlakyTiles(corrupt=[bad]), lambda: NOW).fetch(LAT, LON, 500)
  assert bad not in result["loaded_tile_ids"] and 348170252 in result["loaded_tile_ids"]
  assert not (tmp_path / f"row_{bad}.wdf").exists()


def test_cached_tiles_serve_offline_and_total_loss_still_raises(tmp_path):
  server, clock = FlakyTiles(), [NOW]
  client = FixedTileClient(tmp_path, server, lambda: clock[0])
  first = client.fetch(LAT, LON, 500)
  server.fail = True
  clock[0] += 600
  offline = client.fetch(LAT, LON, 500)
  assert offline["events"] == first["events"] and offline["complete"]
  clock[0] += tiles.CACHE_TTL_MS / 1000
  with pytest.raises(OSError, match="synthetic"):
    client.fetch(LAT, LON, 500)


def test_partial_coverage_replaces_loaded_tiles_and_retains_failed_ones(tmp_path):
  class Partial(Backend):
    def __init__(self):
      super().__init__()
      self.partial = False

    def fetch_fixed(self, *args):
      if not self.partial:
        return NS(events=[event(source_id='waze:fixed:a', tile_id=1), event(source_id='waze:fixed:b', tile_id=2)],
                  complete=True, unknown_count=0, loaded_tiles=2, requested_tiles=2, loaded_tile_ids=(1, 2))
      # Tile 2 lost to the network; tile 1 reloaded without camera "a".
      return NS(events=[event(source_id='waze:fixed:c', tile_id=1)], complete=False, unknown_count=0,
                loaded_tiles=1, requested_tiles=2, loaded_tile_ids=(1,))

    def fetch_mobile(self, *args):
      return NS(events=[], complete=True, unknown_count=0)

  backend = Partial()
  clock, mono = [NOW], [1000.]
  params = Params()
  u = WazeCameraUpdater(params, tmp_path / 'waze', backend=backend, clock=lambda: clock[0], monotonic=lambda: mono[0])
  refresh(u)
  original = next(e for e in u._events['fixed'] if e['source_id'] == 'waze:fixed:b').copy()
  backend.partial = True
  clock[0] += 121
  mono[0] += 121
  refresh(u)
  assert {e['source_id'] for e in u._events['fixed']} == {'waze:fixed:b', 'waze:fixed:c'}
  retained = next(e for e in u._events['fixed'] if e['source_id'] == 'waze:fixed:b')
  assert (retained['observed_at_ms'], retained['expires_at_ms']) == (original['observed_at_ms'], original['expires_at_ms'])
  assert 'fixed:incomplete_coverage' in params.values['SpeedCameraWazeError']


def verified_report(tmp_path):
  backend = WazeBackend(tmp_path / 'verified', transport=lambda *_a, **_k: body(), clock=lambda: NOW_MS / 1000)
  enriched, = backend.enrich_events([report()])
  assert enriched['road_match_status'] == 'verified'
  return enriched


def unavailable_report(tmp_path, **changes):
  def offline(*_args, **_kwargs):
    raise OSError('synthetic mobile network drop')
  backend = WazeBackend(tmp_path / 'offline', transport=offline, clock=lambda: (NOW_MS + 60000) / 1000)
  raw = report()
  raw.update(observed_at_ms=NOW_MS + 60000, expires_at_ms=NOW_MS + 240000, **changes)
  failed, = backend.enrich_events([raw])
  assert failed['road_match_reason'] == ROAD_LOOKUP_UNAVAILABLE and backend.road_error_count == 1
  return failed


def test_lookup_outage_keeps_verified_limit_until_its_original_expiry(tmp_path):
  old = verified_report(tmp_path)
  new = unavailable_report(tmp_path)
  carried, = _carry_road_evidence([old], [new])
  assert carried['observed_at_ms'] == new['observed_at_ms']  # Fresh report observation is kept.
  assert carried['road_observed_at_ms'] == old['road_observed_at_ms']
  assert carried['road_limit_expires_at_ms'] == old['road_limit_expires_at_ms']  # Never rejuvenated.
  within = (NOW_MS + 60000) / 1000
  assert any(c.allowed_auto_control for c in events_to_cameras([carried], within))
  expired = old['road_limit_expires_at_ms'] / 1000
  assert not any(c.allowed_auto_control for c in events_to_cameras([carried], expired))
  assert events_to_cameras([carried], expired)  # The warning itself remains.


def test_completed_lookup_and_other_reports_never_borrow_old_evidence(tmp_path):
  old = verified_report(tmp_path)
  completed = dict(unavailable_report(tmp_path), road_match_reason='no_road_match')
  assert _carry_road_evidence([old], [completed]) == [completed]
  moved = unavailable_report(tmp_path, latitude=old['latitude'] + .001)
  assert _carry_road_evidence([old], [moved]) == [moved]
  other = dict(unavailable_report(tmp_path), source_id='waze:rt:other')
  assert _carry_road_evidence([old], [other]) == [other]
  assert _carry_road_evidence([], [completed]) == [completed]


def test_mobile_requests_respect_rt_spacing_without_penalising_fixed(tmp_path):
  backend = Backend()
  clock, mono = [NOW], [1000.]
  u = WazeCameraUpdater(Params(), tmp_path / 'waze', backend=backend, clock=lambda: clock[0], monotonic=lambda: mono[0])
  refresh(u)
  assert backend.calls == ['fixed', 'mobile']
  mono[0] += 20
  # Moved 1.1 km in 20 s (~200 km/h): fixed refreshes, mobile waits for the 30 s RT spacing.
  assert u.tick(55.01, 37.0, enabled=True, position_valid=True)
  u._worker.join(3)
  assert backend.calls == ['fixed', 'mobile', 'fixed']
  assert 'mobile' not in str(u.params.values.get('SpeedCameraWazeError', ''))
  mono[0] += 11
  assert u.tick(55.01, 37.0, enabled=True, position_valid=True)
  u._worker.join(3)
  assert backend.calls == ['fixed', 'mobile', 'fixed', 'mobile']


def test_road_window_outage_uses_still_valid_cache_without_rejuvenation(tmp_path):
  now, online = [NOW_MS / 1000], [True]
  calls = []

  def transport(url, **_kwargs):
    calls.append(url)
    if not online[0]:
      raise OSError('synthetic mobile network drop')
    return body()

  client = WazeRoadClient(tmp_path, transport, clock=lambda: now[0], monotonic=lambda: 0.)
  first = client.fetch(52.525, 13.405, 50)
  online[0] = False
  now[0] = (NOW_MS + CACHE_TTL_MS - CACHE_REFRESH_MARGIN_MS + 1000) / 1000
  cached = client.fetch(52.525, 13.405, 50)
  assert cached.observed_at_ms == first.observed_at_ms and cached.segments
  assert all(s.expires_at_ms == first.observed_at_ms + CACHE_TTL_MS for s in cached.segments)
  now[0] = (NOW_MS + CACHE_TTL_MS) / 1000
  with pytest.raises(OSError, match='synthetic'):
    client.fetch(52.525, 13.405, 50)


def test_provider_paths_are_reused_across_ticks_with_budget_still_charged(monkeypatch):
  from test_camera_provider_roads import camera, graph
  camera_provider_roads._path_cache.clear()
  item = camera()
  parses = []
  original = camera_provider_roads._parse_path

  def counted(*args):
    parses.append(args[0])
    return original(*args)

  monkeypatch.setattr(camera_provider_roads, '_parse_path', counted)
  first, second = graph(), graph()
  path = first._path(item)
  assert path and second._path(item) == path
  assert len(parses) == 1
  assert first._budget == second._budget < camera_provider_roads.MAX_PROJECTIONS
  starved = graph()
  starved._budget = 1
  assert starved._path(item) is None and starved._budget == 1
