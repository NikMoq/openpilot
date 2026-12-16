"""Memory regressions: retained geometry ownership and time-safe conversion reuse."""
# ruff: noqa: F811 - imported pytest fixture is injected by name
import pytest

from test_yandex_updater import Backend, event, finish, module, setup, tick  # noqa: F401


def test_partial_merge_reuses_owned_geometry_and_preserves_backend_isolation(module, tmp_path):
  updater, _, _, _, _ = setup(module, tmp_path)
  backend_event = event(road_geometry=[[8., 50.], [8.01, 50.01]])
  owned = updater._validate([backend_event])
  backend_event['road_geometry'][0][0] = 99.
  assert owned[0]['road_geometry'][0][0] == 8.
  merged = updater._merge(owned, updater._validate([event('yandex:native:2')]))
  assert merged[0] is owned[0]
  assert merged[0]['road_geometry'] is owned[0]['road_geometry']
  assert len(merged) == 2


def test_partial_merge_still_enforces_aggregate_budget(module, tmp_path, monkeypatch):
  updater, _, _, _, _ = setup(module, tmp_path)
  left = updater._validate([event(payload='x' * 100)])
  right = updater._validate([event('yandex:native:2', payload='x' * 100)])
  monkeypatch.setattr(module, 'MAX_BYTES', 200)
  with pytest.raises(ValueError, match='byte budget'):
    updater._merge(left, right)


def test_snapshot_reuses_conversion_but_expires_and_replaces(module, tmp_path, monkeypatch):
  backend = Backend()
  backend.events = [event()]
  updater, _, _, clock, _ = setup(module, tmp_path, backend)
  tick(updater)
  finish(updater)
  original = module.events_to_cameras
  calls = []
  def convert(events, now):
    calls.append(now)
    return original(events, now)
  monkeypatch.setattr(module, 'events_to_cameras', convert)
  first = updater.snapshot()
  clock[0] += 10
  second = updater.snapshot()
  assert second == first
  assert second[0] is not first[0]
  assert second[0].source_params is not first[0].source_params
  assert len(calls) == 1
  clock[0] = 1180
  assert updater.snapshot() == ()
  assert len(calls) == 2
  # A genuinely new snapshot with the same ID must replace expired evidence.
  updater._events = updater._validate([event()])
  clock[0] = 1000
  assert updater.snapshot()
  assert len(calls) == 3
  tick(updater, enabled=False)
  assert updater.snapshot() == ()
  assert updater._camera_cache == ()



def test_snapshot_cache_cannot_publish_after_generation_change(module, tmp_path, monkeypatch):
  updater, _, _, _, _ = setup(module, tmp_path)
  updater._enabled = True
  updater._events = updater._validate([event()])
  original = module.events_to_cameras
  def invalidate(events, now):
    result = original(events, now)
    tick(updater, enabled=False)
    return result
  monkeypatch.setattr(module, 'events_to_cameras', invalidate)
  assert updater.snapshot() == ()
  assert updater._camera_cache == ()


def test_snapshot_cache_rechecks_future_observation_and_clock_rollback(module, tmp_path, monkeypatch):
  updater, _, _, clock, _ = setup(module, tmp_path)
  updater._enabled = True
  updater._events = updater._validate([dict(source_id='yandex:native:future', observed_at=1010, expires_at=1180)])
  assert updater.snapshot() == ()
  clock[0] = 1010
  assert updater.snapshot()
  clock[0] = 1000
  assert updater.snapshot() == ()



def test_snapshot_caller_cannot_poison_cached_evidence(module, tmp_path):
  updater, _, _, _, _ = setup(module, tmp_path)
  updater._enabled = True
  updater._events = updater._validate([event()])
  first = updater.snapshot()
  first[0].source_params['source_id'] = 'poisoned'
  first[0].source_params['new_field'] = 'untrusted'
  fresh = updater.snapshot()
  assert fresh[0].source_params['source_id'] == 'yandex:native:1'
  assert 'new_field' not in fresh[0].source_params
  assert updater._events[0]['source_id'] == 'yandex:native:1'
