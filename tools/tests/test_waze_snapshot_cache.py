"""Cache equivalence at source/road expiry and defensive return ownership."""
import threading

from test_waze_policy import event, NOW
from test_waze_road_policy import road_event
from test_waze_updater import Params
from openpilot.sunnypilot.mapd import waze_updater as module


def updater(tmp_path, monkeypatch, raw):
  now, calls = [NOW], []
  original = module.events_to_cameras
  def convert(events, stamp):
    calls.append(stamp)
    return original(events, stamp)
  monkeypatch.setattr(module, 'events_to_cameras', convert)
  instance = module.WazeCameraUpdater(Params(), tmp_path, clock=lambda: now[0])
  instance._enabled = True
  instance._events = {'fixed': [], 'mobile': [raw]}
  return instance, now, calls, original


def test_unchanged_snapshot_reuses_json_but_defends_mutable_params(tmp_path, monkeypatch):
  u, clock, calls, original = updater(tmp_path, monkeypatch, event())
  first = u.snapshot()
  assert first
  raw_json = first[0].source_params['waze_event']
  first[0].source_params['waze_event'] = 'tampered'
  clock[0] += 1
  second = u.snapshot()
  assert second[0].source_params['waze_event'] is raw_json
  assert len(calls) == 1
  assert second == tuple(original(tuple(u._events['mobile']), clock[0]))


def test_source_expiry_and_clock_rollback_recompute(tmp_path, monkeypatch):
  raw = event(expires_at_ms=int((NOW + 2) * 1000))
  u, clock, calls, original = updater(tmp_path, monkeypatch, raw)
  assert u.snapshot()
  clock[0] += 2
  assert not u.snapshot()
  clock[0] = NOW
  assert u.snapshot() == tuple(original([raw], NOW))
  assert len(calls) == 3


def test_road_expiry_downgrades_to_warning_at_exact_boundary(tmp_path, monkeypatch):
  raw = road_event(road_limit_expires_at_ms=int((NOW + 2) * 1000))
  u, clock, calls, original = updater(tmp_path, monkeypatch, raw)
  assert any(c.allowed_auto_control for c in u.snapshot())
  clock[0] += 2
  result = u.snapshot()
  assert result and not any(c.allowed_auto_control for c in result)
  assert result == tuple(original([raw], clock[0])) and len(calls) == 2


def test_replaced_group_and_generation_invalidate(tmp_path, monkeypatch):
  u, clock, calls, _ = updater(tmp_path, monkeypatch, event())
  u.snapshot()
  u._events['mobile'] = [event(source_id='waze:new')]
  assert u.snapshot()[0].source_id == 'waze:new'
  u.tick(55, 37, enabled=False, position_valid=True)
  assert u.snapshot() == () and u._snapshot_cache is None
  u._enabled = True
  u.snapshot()
  assert len(calls) == 3



def test_disable_during_conversion_cannot_publish_old_generation(tmp_path, monkeypatch):
  u, _, _, original = updater(tmp_path, monkeypatch, event())
  started, release = threading.Event(), threading.Event()
  def blocked(events, now):
    started.set()
    assert release.wait(3)
    return original(events, now)
  monkeypatch.setattr(module, 'events_to_cameras', blocked)
  returned = []
  thread = threading.Thread(target=lambda: returned.append(u.snapshot()))
  thread.start()
  assert started.wait(2)
  u.tick(55, 37, enabled=False, position_valid=True)
  release.set()
  thread.join(3)
  assert not thread.is_alive() and returned == [()]
  assert u._snapshot_cache is None



def test_group_shape_changed_during_conversion_rejects_old_snapshot(tmp_path, monkeypatch):
  u, _, _, original = updater(tmp_path, monkeypatch, event())
  def changed(events, now):
    result = original(events, now)
    with u._lock:
      u._events['extra'] = []
    return result
  monkeypatch.setattr(module, 'events_to_cameras', changed)
  assert u.snapshot() == () and u._snapshot_cache is None


def test_refresh_publication_releases_cached_old_groups(tmp_path, monkeypatch):
  from test_waze_updater import Backend
  raw = event()
  u, _, _, _ = updater(tmp_path, monkeypatch, raw)
  old_groups = tuple(u._events.values())
  assert u.snapshot() and u._snapshot_cache is not None
  backend = Backend()
  u.backend = backend
  # The real publication path must revoke the cache immediately, not defer
  # freeing its references until the next mapd snapshot call.
  u._refresh((55, 37), ['mobile'], u._generation)
  assert u._events['mobile'] is not old_groups[1]
  assert u._snapshot_cache is None
