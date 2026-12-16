"""mapd memory housekeeping and allocation reuse must not change camera results."""
import json
from dataclasses import replace

import pytest

from test_yandex_policy import NOW, event
from openpilot.sunnypilot.mapd import yandex_policy
from openpilot.sunnypilot.mapd.memory_guard import M_ARENA_MAX, MemoryGuard, read_rss_kb
from openpilot.sunnypilot.mapd.speed_cameras import CameraSpatialIndex, SpeedCamera


class FakeLibc:
  def __init__(self, fail=False):
    self.calls = []
    self.fail = fail

  def mallopt(self, option, value):
    self.calls.append(('mallopt', option, value))
    if self.fail:
      raise OSError('unsupported')
    return 1

  def malloc_trim(self, pad):
    self.calls.append(('malloc_trim', pad))
    if self.fail:
      raise OSError('unsupported')
    return 1


class Clock:
  def __init__(self):
    self.now = 100.

  def __call__(self):
    return self.now


def test_guard_caps_arenas_and_collects_before_trimming_on_interval():
  libc, clock, order, logs = FakeLibc(), Clock(), [], []
  def collect():
    order.append('collect')
    return 7
  original_trim = libc.malloc_trim
  def trim(pad):
    order.append('trim')
    return original_trim(pad)
  libc.malloc_trim = trim
  guard = MemoryGuard(libc=libc, monotonic=clock, collect=collect, rss_reader=lambda: 1234,
                      logger=lambda name, **fields: logs.append((name, fields)))
  assert libc.calls[0] == ('mallopt', M_ARENA_MAX, 2) and guard.arena_limited
  guard.tick()
  assert order == ['collect', 'trim'] and guard.last_collected == 7
  assert logs == [('mapd_memory', {'rss_kb': 1234, 'peak_rss_kb': 1234, 'arena_limited': True, 'gc_collected': 7})]
  clock.now += 29
  guard.tick()
  assert order == ['collect', 'trim'] and len(logs) == 1
  clock.now += 1
  guard.tick()
  assert order == ['collect', 'trim'] * 2 and len(logs) == 1
  clock.now += 30
  guard.tick()
  assert len(logs) == 2


def test_guard_never_raises_without_glibc_or_on_failures():
  def broken():
    raise RuntimeError('collector failure')
  guard = MemoryGuard(libc=FakeLibc(fail=True), monotonic=Clock(), collect=broken, rss_reader=lambda: None,
                      logger=lambda *a, **k: (_ for _ in ()).throw(RuntimeError('log failure')))
  assert not guard.arena_limited
  guard.tick()
  assert not guard.trim()
  no_libc = MemoryGuard(libc=None, monotonic=Clock(), collect=lambda: 0, rss_reader=lambda: 10)
  no_libc._libc = None
  no_libc.tick()
  assert not no_libc.trim()


def test_read_rss_parses_proc_status(tmp_path):
  status = tmp_path / 'status'
  status.write_text('Name:\tpython\nVmPeak:\t  999 kB\nVmRSS:\t   51234 kB\n', encoding='ascii')
  assert read_rss_kb(str(status)) == 51234
  assert read_rss_kb(str(tmp_path / 'missing')) is None


def _original_filter(cameras, now):
  # Pre-cache implementation, kept verbatim as the behavioural reference.
  result = []
  for camera in cameras:
    camera_event = yandex_policy._event(camera)
    if camera_event is None or not yandex_policy._fresh(camera_event, now):
      continue
    if camera in yandex_policy.events_to_cameras((camera_event,), now):
      result.append(camera)
  return result


def _cases():
  fixed = yandex_policy.events_to_cameras([event()], NOW)
  mobile = yandex_policy.events_to_cameras([event('mobile', 'mobile_control')], NOW)
  police = yandex_policy.events_to_cameras([event('warning', 'police')], NOW)
  camera = fixed[0]
  record = json.loads(camera.source_params['yandex_event'])
  record['longitude'] += .01
  tampered = [replace(camera, speed_limit_kph=70), replace(camera, source_id='yandex:fake'),
              replace(camera, source_params={'yandex_event': json.dumps(record)}),
              replace(camera, source_params={'yandex_event': 'not json'}),
              replace(camera, source_params={'yandex_event': 'x' * 20000}),
              replace(camera, source_params={'yandex_event': 5}),
              replace(camera, source_params={}), replace(camera, source_params=None)]
  return [*fixed, *mobile, *police, *tampered, SpeedCamera(45., 38., camera_type='speedcamonline:1')]


@pytest.mark.parametrize('offset', [-2, -1, 0, 1, 179.999, 180, 299.999, 300, 301, float('nan'), float('inf')])
def test_cached_yandex_admission_matches_reference_at_every_time_boundary(offset):
  cameras = _cases()
  now = NOW + offset
  # Twice: the second call is served from the admission cache.
  assert yandex_policy.filter_fresh_yandex(cameras, now) == _original_filter(cameras, now)
  assert yandex_policy.filter_fresh_yandex(cameras, now) == _original_filter(cameras, now)


def test_cached_yandex_admission_does_not_reparse_each_tick(monkeypatch):
  cameras = yandex_policy.events_to_cameras([event()], NOW)
  yandex_policy._admission.cache_clear()
  calls = []
  original = yandex_policy.events_to_cameras
  def counted(*args):
    calls.append(args)
    return original(*args)
  monkeypatch.setattr(yandex_policy, 'events_to_cameras', counted)
  for tick in range(10):
    assert yandex_policy.filter_fresh_yandex(cameras, NOW + tick) == cameras
  assert len(calls) == 1
  assert not yandex_policy.filter_fresh_yandex(cameras, NOW + 300)


def test_merge_with_supplied_base_index_matches_rebuilt_index():
  forward = event()
  additions = yandex_policy.events_to_cameras([forward, event('warning', 'police')], NOW)
  qualified = SpeedCamera(45.0005, 38., 50., camera_type='speedcamonline:1', source_id='russian')
  base = [qualified, SpeedCamera(46., 39., camera_type='speedcamonline:1', source_id='far')]
  expected = yandex_policy.merge_yandex_sources(base, additions, NOW)

  class Chained:
    def __init__(self, *indices):
      self.indices = indices
    def query(self, *args):
      for index in self.indices:
        yield from index.query(*args)

  supplied = Chained(CameraSpatialIndex(base[:1]), CameraSpatialIndex(base[1:]))
  assert yandex_policy.merge_yandex_sources(base, additions, NOW, base_index=supplied) == expected
