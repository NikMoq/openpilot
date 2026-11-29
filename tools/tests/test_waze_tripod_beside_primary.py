"""Synthetic drive: a tripod reported beside a one-way national camera must stay visible.

Field report: Waze announced a tripod, the comma showed nothing. A qualified
national camera within 50 m hid every undirected provider warning, although a
one-way camera is invisible from the opposite approach. No network or vehicle IO.
"""
import math
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
for name, relative in [('openpilot', '.'), ('openpilot.sunnypilot', 'sunnypilot'), ('openpilot.sunnypilot.mapd', 'sunnypilot/mapd')]:
  if name not in sys.modules:
    module = ModuleType(name)
    module.__path__ = [str(ROOT / relative)]
    sys.modules[name] = module

from openpilot.sunnypilot.mapd import waze_policy, yandex_policy
from openpilot.sunnypilot.mapd.speed_cameras import (CameraSpatialIndex, SpeedCamera, find_nearest_camera,
                                                     find_nearest_control_camera, transient_report_beside_primary)

NOW = 1_800_000_000
LAT, LON = 55.75, 37.6
M_LAT = 1 / 111_320  # degrees per metre north


def tripod(**overrides):
  values = dict(source='waze', source_kind='mobile', source_id='waze:rt:tripod', raw_type='POLICE',
                raw_subtype='POLICE_WITH_MOBILE_CAMERA', latitude=LAT + 30 * M_LAT, longitude=LON,
                heading_raw=None, published_at_ms=(NOW - 600) * 1000, observed_at_ms=NOW * 1000,
                expires_at_ms=(NOW + 1800) * 1000)
  values.update(overrides)
  return values


def national(direction=0., direction_type=1, second=None):
  # Qualified iGo camera: northbound only unless stated otherwise.
  return SpeedCamera(LAT, LON, 60., direction, 'speedcamonline:1', direction_type, second_direction_deg=second, source_id='ru:1')


def warning_for(cameras, metres_from_camera, heading):
  """Car on the same road, approaching from north (heading 180) or south (heading 0)."""
  latitude = LAT + metres_from_camera * M_LAT
  return find_nearest_camera(CameraSpatialIndex(cameras), latitude, LON, heading_deg=heading, max_distance_m=500)


def merged_waze(primary):
  cameras = waze_policy.events_to_cameras([tripod()], NOW)
  return waze_policy.merge_camera_sources([primary], cameras, NOW)


def test_southbound_driver_sees_tripod_beside_northbound_camera():
  merged = merged_waze(national())
  match = warning_for(merged, 400, 180)
  assert match is not None and match.camera.source_id == 'waze:rt:tripod'
  assert match.camera.camera_type == 'waze:mobile:POLICE_WITH_MOBILE_CAMERA'


def test_northbound_driver_still_gets_the_qualified_camera_not_the_tripod():
  merged = merged_waze(national())
  match = warning_for(merged, -400, 0)
  assert match is not None and match.camera.source_id == 'ru:1' and match.camera.speed_limit_kph == 60
  # The tripod is restricted to the uncovered approach; it never shadows the primary.
  tripod_camera = next(c for c in merged if c.source_id == 'waze:rt:tripod')
  assert tripod_camera.direction_deg == 180 and tripod_camera.direction_type == 1
  assert tripod_camera.second_direction_deg is None


def test_control_selection_is_unchanged():
  merged = merged_waze(national())
  assert not next(c for c in merged if c.source_id == 'waze:rt:tripod').allowed_auto_control
  south = find_nearest_control_camera(CameraSpatialIndex(merged), LAT + 400 * M_LAT, LON, 180, 1)
  assert south is None  # warning only: a raw report never supplies a control limit
  north = find_nearest_control_camera(CameraSpatialIndex(merged), LAT - 400 * M_LAT, LON, 0, 1)
  assert north is not None and north.camera.source_id == 'ru:1'


@pytest.mark.parametrize('primary', [national(None, None), national(0., 0), national(0., 2), national(0., 1, second=180.)],
                         ids=['undirected', 'all_directions', 'both_ways', 'two_headings'])
def test_primary_covering_every_approach_still_hides_the_report(primary):
  assert merged_waze(primary) == [primary]


def test_fixed_waze_warning_still_cannot_shadow_the_primary():
  fixed = dict(source='waze', source_kind='fixed', source_id='waze:fixed:row:1:2:x', latitude=LAT, longitude=LON,
               raw_type='CAMERA', raw_subtype='SPEED_CAMERA', category_raw=2, heading_raw=0, speed_raw=60,
               observed_at_ms=NOW * 1000, expires_at_ms=(NOW + 43200) * 1000, published_at_ms=None)
  primary = national()
  assert waze_policy.merge_camera_sources([primary], waze_policy.events_to_cameras([fixed], NOW), NOW) == [primary]


def test_far_tripod_is_untouched():
  far = waze_policy.events_to_cameras([tripod(latitude=LAT + 80 * M_LAT)], NOW)
  merged = waze_policy.merge_camera_sources([national()], far, NOW)
  assert merged[1] is not None and merged[1].direction_deg is None


def test_perpendicular_one_way_cameras_leave_two_approaches():
  east = SpeedCamera(LAT, LON + 1e-5, 60., 90., 'speedcamonline:1', 1, source_id='ru:2')
  restricted = transient_report_beside_primary(waze_policy.events_to_cameras([tripod()], NOW)[0], [national(), east])
  assert restricted.direction_deg == 180 and restricted.second_direction_deg == 270


def test_merge_result_does_not_depend_on_supplied_index():
  primary = national()
  cameras = waze_policy.events_to_cameras([tripod()], NOW)
  assert (waze_policy.merge_camera_sources([primary], cameras, NOW, russian_index=CameraSpatialIndex([primary])) ==
          waze_policy.merge_camera_sources([primary], cameras, NOW))


def test_tripod_expires_on_its_own_freshness():
  cameras = waze_policy.events_to_cameras([tripod()], NOW)
  assert waze_policy.merge_camera_sources([national()], cameras, NOW + 180) == [national()]


def yandex_police():
  # Shape of test_yandex_policy.event('warning', 'police'), moved beside the national camera.
  lat = LAT + 30 * M_LAT
  return dict(source='yandex', source_kind='warning', source_id='yandex:native:police', source_sdk='4.45.0-full',
              tags=['police'], observed_at=NOW, expires_at=NOW + 300, ttl_basis='local_policy_cap',
              longitude=LON, latitude=lat, road_geometry=[[LON, lat - 5e-4], [LON, lat + 5e-4]], road_heading_deg=0.,
              position_index=0, position_fraction=.5, route_position_longitude=LON, route_position_latitude=lat,
              report_route_distance_m=0., road_limit_raw_mps=16.66666603088379, road_limit_kph=60,
              road_limit_raw_unit='m/s', road_limit_unit='km/h', speed_limit_confidence='native_rle_verified_against_sdk_edges',
              road_limit_direction_basis='acquired_route_forward_edge', auto_control_eligible=False)


def test_yandex_patrol_beside_one_way_camera_follows_the_same_rule():
  cameras = yandex_policy.events_to_cameras([yandex_police()], NOW)
  assert len(cameras) == 1 and cameras[0].direction_deg is None
  merged = yandex_policy.merge_yandex_sources([national()], cameras, NOW)
  south = warning_for(merged, 400, 180)
  assert south is not None and south.camera.source_id == 'yandex:native:police'
  assert warning_for(merged, -400, 0).camera.source_id == 'ru:1'
  assert yandex_policy.merge_yandex_sources([national(None, None)], cameras, NOW) == [national(None, None)]


def test_heading_math_is_finite():
  restricted = next(c for c in merged_waze(national(350.)) if c.source_id == 'waze:rt:tripod')
  assert math.isclose(restricted.direction_deg, 170.)
