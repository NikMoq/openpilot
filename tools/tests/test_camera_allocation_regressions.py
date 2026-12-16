"""Avoid repeated allocation without changing provider admission or expiry."""
import pytest

from test_camera_provider_roads import camera, graph
from test_yandex_policy import NOW
from openpilot.sunnypilot.mapd import yandex_policy


@pytest.mark.parametrize('expired', [False, True])
def test_empty_yandex_merge_does_not_index_entire_base(monkeypatch, expired):
  item = camera()
  def forbidden_index(*args):
    raise AssertionError('no fresh additions require no suppression index')
  monkeypatch.setattr(yandex_policy, 'CameraSpatialIndex', forbidden_index)
  assert yandex_policy.merge_yandex_sources([item], [item] if expired else [], NOW + 300) == [item]


def test_provider_path_reuses_this_ticks_admission_and_rechecks_next_tick(monkeypatch):
  item = camera()
  original = yandex_policy.filter_fresh_yandex
  calls = []
  def counted(*args):
    calls.append(args[1])
    return original(*args)
  monkeypatch.setattr(yandex_policy, 'filter_fresh_yandex', counted)
  current = graph()
  assert current.camera_is_fresh(item)
  assert current._path(item)
  assert current._path(item)
  assert calls == [NOW]
  expired = graph(now=NOW + 300)
  assert not expired.camera_is_fresh(item)
  assert expired._path(item) is None
  assert calls == [NOW, NOW + 300]
