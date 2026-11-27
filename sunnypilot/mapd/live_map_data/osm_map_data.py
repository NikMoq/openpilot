"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import math
import os
import platform
import time
from dataclasses import replace

from cereal import log
from openpilot.common.params import Params
from openpilot.system.hardware.hw import Paths
from openpilot.sunnypilot.mapd.camera_database import load_database
from openpilot.sunnypilot.mapd.camera_osm_bridge import OfflineOsmBridge
from openpilot.sunnypilot.mapd.camera_provider_roads import ProviderRoadGraph
from openpilot.sunnypilot.mapd.camera_speed_source import CameraSpeedSource, MAX_POSITION_AGE_S, camera_identity
from openpilot.sunnypilot.mapd.camera_odometry import CameraOdometry, car_speed_sample
from openpilot.sunnypilot.mapd.camera_updater import CameraParams
from openpilot.sunnypilot.mapd.waze_updater import WazeCameraUpdater
from openpilot.sunnypilot.mapd.waze_policy import merge_camera_sources
from openpilot.sunnypilot.mapd.yandex_updater import YandexCameraUpdater
from openpilot.sunnypilot.mapd.yandex_policy import filter_fresh_yandex, merge_yandex_sources
from openpilot.sunnypilot.mapd.live_map_data.base_map_data import BaseMapData
from openpilot.sunnypilot.mapd.speed_cameras import CameraSpatialIndex, find_nearest_camera
from openpilot.sunnypilot.navd.helpers import Coordinate


def _llk_now_s():
  # Native MessageBuilder timestamps use nanos_since_boot(): CLOCK_BOOTTIME
  # on Linux, CLOCK_MONOTONIC on Apple (common/timing.h). Unlike BOOTTIME,
  # Python monotonic excludes Linux suspend time. Keep CAN's Python-produced
  # timestamps and SubMaster receipt clocks in their own monotonic domain.
  if hasattr(time, 'CLOCK_BOOTTIME'):
    return time.clock_gettime(time.CLOCK_BOOTTIME)
  return time.monotonic()


class _ChainedIndex:
  """query() over disjoint indices; callers here only test membership/any()."""
  def __init__(self, indices):
    self._indices = tuple(indices)

  def query(self, latitude, longitude, radius_m):
    for index in self._indices:
      yield from index.query(latitude, longitude, radius_m)


class OsmMapData(BaseMapData):
  def __init__(self):
    super().__init__()
    self.mem_params = Params("/dev/shm/params") if platform.system() != "Darwin" else self.params
    self.camera_params = CameraParams()
    self.waze_updater = WazeCameraUpdater(self.camera_params, os.path.join(Paths.mapd_root(), "waze"))
    self.yandex_updater = YandexCameraUpdater(self.camera_params, os.path.join(Paths.mapd_root(), "yandex"))
    self._camera_sources_key = None
    configured_path = self.camera_params.get("SpeedCameraDatabasePath")
    self.camera_database_path = configured_path or os.path.join(Paths.mapd_root(), "speed_cameras.json")
    self.camera_database = None
    self.camera_database_mtime = None
    self.camera_index = None
    self.camera_match = None
    self.camera_control_match = None
    self.camera_speed_source = CameraSpeedSource()
    self.camera_selection = self.camera_speed_source.selection
    self.camera_graph_status = None
    self.camera_osm_bridge = OfflineOsmBridge(Paths.mapd_root())
    self.camera_enabled = True
    self.camera_warning_enabled = True
    self.camera_alert_distance_m = 300

  def _refresh_camera_config(self) -> None:
    configured_path = self.camera_params.get("SpeedCameraDatabasePath")
    configured_path = configured_path or os.path.join(Paths.mapd_root(), "speed_cameras.json")
    if configured_path != self.camera_database_path:
      self.camera_database_path = configured_path
      self.camera_database = None
      self.camera_database_mtime = None
      self.camera_index = None
    enabled = str(self.camera_params.get("SpeedCameraEnabled") or "1").strip().lower()
    self.camera_warning_enabled = enabled not in ("0", "false", "no", "off")
    self.camera_enabled = self.camera_warning_enabled or self.camera_params.get("SpeedCameraControlEnabled") == "1"
    try:
      distance = int(self.camera_params.get("SpeedCameraReactionDistance") or 300)
    except (TypeError, ValueError):
      distance = 300
    self.camera_alert_distance_m = distance if distance in range(50,1001,50) else 300

  def _load_russian_camera_database(self) -> None:
    self._refresh_camera_config()
    try:
      mtime = os.path.getmtime(self.camera_database_path)
    except OSError:
      self.camera_database = None
      self.camera_database_mtime = None
      self.camera_index = None
      self.camera_match = None
      return
    if mtime != self.camera_database_mtime:
      self.camera_database = load_database(self.camera_database_path, max_age_s=7 * 24 * 3600)
      self.camera_database_mtime = mtime
      self.camera_index = None

  def _load_camera_database(self) -> None:
    previous_index = self.camera_index
    self._load_russian_camera_database()
    now = time.time()  # noqa: TID251 - persisted provider observations use Unix time
    if self.camera_database is not None and now - self.camera_database.fetched_at > 7 * 24 * 3600:
      self.camera_database = None
    updater = getattr(self, 'waze_updater', None)
    if updater is not None:
      position = self.last_position
      enabled = self.camera_params.get('SpeedCameraWazeEnabled') == '1' and self.camera_enabled
      updater.tick(position.latitude if position is not None else math.nan,
                   position.longitude if position is not None else math.nan,
                   enabled=enabled, position_valid=bool(self.localizer_valid and self.sm['liveLocationKalman'].gpsOK))
      waze = updater.snapshot()
    else:
      waze = ()  # Compatibility for offline publishers created without background workers.
    yandex_updater = getattr(self, 'yandex_updater', None)
    if yandex_updater is not None:
      position = self.last_position
      enabled = self.camera_params.get('SpeedCameraYandexEnabled') == '1' and self.camera_enabled
      yandex_updater.tick(position.latitude if position is not None else math.nan,
                          position.longitude if position is not None else math.nan,
                          heading=self.last_bearing, enabled=enabled,
                          position_valid=bool(self.localizer_valid and self.sm['liveLocationKalman'].gpsOK))
      yandex = tuple(filter_fresh_yandex(yandex_updater.snapshot(), now)) if enabled else ()
    else:
      yandex = ()
    signature = (self.camera_database_path, self.camera_database_mtime, id(self.camera_database),
                 tuple((c.source_id, c.source_params.get('waze_event')) for c in waze),
                 tuple((c.source_id, c.source_params.get('yandex_event')) for c in yandex))
    if signature != getattr(self, '_camera_sources_key', None):
      russian = self.camera_database.cameras if self.camera_database is not None else ()
      # Only provider merges consult a suppression index; without provider
      # cameras keep the single final index build.
      russian_index = self._russian_camera_index(russian) if waze or yandex else None
      with_waze = merge_camera_sources(russian, waze, now, russian_index=russian_index)
      # merge_camera_sources returns list(russian) followed by admitted Waze cameras.
      waze_added = with_waze[len(russian):]
      base_index = _ChainedIndex((russian_index, CameraSpatialIndex(waze_added))) if waze_added else russian_index
      combined = merge_yandex_sources(with_waze, yandex, now, base_index=base_index)
      self.camera_index = CameraSpatialIndex(combined) if self.camera_database is not None or combined else None
      self._camera_sources_key = signature
      self._camera_sources_database_reference = self.camera_database
    else:
      self.camera_index = previous_index

  def _russian_camera_index(self, russian):
    # The national database can hold tens of thousands of cameras. Provider
    # refreshes change the merge signature every minute; rebuilding this index
    # each time only churned the heap. Reuse it while the database object lives.
    cached = getattr(self, '_russian_index_cache', None)
    if cached is not None and cached[0] is self.camera_database and cached[1] is russian:
      return cached[2]
    index = CameraSpatialIndex(russian)
    self._russian_index_cache = (self.camera_database, russian, index)
    return index

  def get_speed_camera(self):
    self._load_camera_database()
    self.camera_control_match = None
    expired = False  # Each provider is aged independently before merging.
    if not self.localizer_valid or not self.camera_enabled or self.camera_index is None or self.last_position is None:
      self.camera_match = None
    else:
      self.camera_match = find_nearest_camera(
        self.camera_index,
        self.last_position.latitude,
        self.last_position.longitude,
        heading_deg=self.last_bearing,
        # Warning visibility shares the configured reaction zone; the separate
        # control source retains its independent5km lookahead.
        max_distance_m=self.camera_alert_distance_m,
      ) if self.camera_warning_enabled else None
    if self.camera_params.get("SpeedCameraControlEnabled") == "1":
      # Selection consumes the local database and localized trajectory.
      self._update_camera_source(database_reason='camera_database_stale' if expired else 'camera_database_missing')
    else:
      self.camera_speed_source = CameraSpeedSource()
      self.camera_selection = self.camera_speed_source.selection
      self._set_camera_graph_status('disabled')
    self._update_warning_odometry()
    return self.camera_match

  def _update_warning_odometry(self):
    self.camera_warning_tracking = False
    self.camera_warning_passed = False
    if not hasattr(self,'camera_warning_odometry'):
      self.camera_warning_odometry = CameraOdometry()
      self.camera_warning_retained = None
      self.camera_warning_completed = []
      self.camera_warning_fix_time = None
      self.camera_warning_position = None
    if not self.camera_warning_enabled:
      self.camera_warning_retained = None
      self.camera_warning_odometry = CameraOdometry()
      self.camera_warning_fix_time = None
      self.camera_warning_position = None
      return
    retained = self.camera_warning_retained
    if retained is not None and retained.camera.camera_type.startswith('waze:'):
      from openpilot.sunnypilot.mapd.waze_policy import filter_fresh_waze
      if (self.camera_params.get('SpeedCameraWazeEnabled') != '1' or
          not filter_fresh_waze((retained.camera,), time.time())):  # noqa: TID251 - source observations use Unix time
        self.camera_warning_retained = None
        self.camera_warning_odometry = CameraOdometry()
        self.camera_warning_fix_time = self.camera_warning_position = None
    retained = self.camera_warning_retained
    if retained is not None and retained.camera.camera_type.startswith('yandex:'):
      from openpilot.sunnypilot.mapd.yandex_policy import filter_fresh_yandex
      if (self.camera_params.get('SpeedCameraYandexEnabled') != '1' or
          not filter_fresh_yandex((retained.camera,), time.time())):  # noqa: TID251 -- source UNIX time
        self.camera_warning_retained = None
        self.camera_warning_odometry = CameraOdometry()
        self.camera_warning_fix_time = self.camera_warning_position = None
    now = time.monotonic()
    position_time = self.sm.logMonoTime['liveLocationKalman'] / 1_000_000_000
    trusted = bool(self.localizer_valid and self.sm['liveLocationKalman'].gpsOK)
    sample = car_speed_sample(self.sm,now)
    position = (self.last_position.latitude, self.last_position.longitude) if self.last_position is not None else None
    same_camera = self.camera_match is None or (
      self.camera_warning_retained is not None and
      camera_identity(self.camera_match.camera) == camera_identity(self.camera_warning_retained.camera))
    same_fix = trusted and same_camera and self.camera_warning_fix_time is not None and (
      self.camera_warning_fix_time == position_time or self.camera_warning_position == position)
    if self.camera_match is not None and camera_identity(self.camera_match.camera) in self.camera_warning_completed:
      self.camera_match = None
    if trusted and not same_fix and self.camera_match is not None:
      identity = camera_identity(self.camera_match.camera)
      self.camera_warning_retained = self.camera_match
      self.camera_warning_odometry.anchor(identity,self.camera_match.distance_m,sample)
      self.camera_warning_fix_time = position_time
      self.camera_warning_position = position
    elif not trusted or same_fix:
      retained = self.camera_warning_retained
      # A still-qualified duplicate sample may retain its existing warning while
      # CAN is absent; it must never reset the distance integration anchor.
      if not trusted:
        self.camera_match = None
      if retained is not None:
        identity = camera_identity(retained.camera)
        remaining = self.camera_warning_odometry.advance(identity,sample)
        if remaining is not None:
          if remaining <= 0:
            self.camera_warning_completed = (self.camera_warning_completed+[identity])[-128:]
            self.camera_warning_retained = None
            self.camera_match = None
            self.camera_warning_passed = True
          else:
            self.camera_match = replace(retained,distance_m=remaining)
            self.camera_warning_tracking = True
    selection = self.camera_selection
    if selection.pass_proven and self.camera_match is not None and camera_identity(self.camera_match.camera) == selection.camera_id:
      self.camera_warning_completed = (self.camera_warning_completed+[selection.camera_id])[-128:]
      self.camera_match = None
      self.camera_warning_retained = None

  def _set_camera_graph_status(self, status):
    # Params.put is an atomic file replacement; do not fsync unchanged status
    # every mapd tick, including while an offline worker is backing off.
    if status != getattr(self, 'camera_graph_status', None):
      self.camera_params.put('SpeedCameraRoadGraphStatus', status)
      self.camera_graph_status = status

  def _update_camera_source(self, database_reason='camera_database_missing'):
    reaction = self.camera_alert_distance_m
    now = _llk_now_s()
    # This clock identifies LLK state samples; it does not establish a new
    # satellite fix. Native localizer validity owns localization health.
    position_time = self.sm.logMonoTime['liveLocationKalman'] / 1_000_000_000
    position = self.last_position
    latitude = position.latitude if position is not None else math.nan
    longitude = position.longitude if position is not None else math.nan
    position_valid = bool(self.localizer_valid and self.sm['liveLocationKalman'].gpsOK)
    if getattr(self, 'camera_osm_bridge', None) is None:
      self.camera_osm_bridge = OfflineOsmBridge(Paths.mapd_root())
    if position_valid:
      self.camera_osm_bridge.tick(latitude, longitude)
    roads = self.camera_osm_bridge.snapshot
    provider_roads = ProviderRoadGraph(roads, now_s=time.time())  # noqa: TID251 -- provider source expiry uses UNIX time
    self.camera_selection = self.camera_speed_source.update(
      self.camera_index or (), latitude, longitude, self.last_bearing,
      gps_valid=position_valid and self.camera_index is not None,
      fix_time_s=position_time, now_s=now,
      reaction_distance_m=reaction, road_graph=provider_roads)
    self.camera_selection = self.camera_speed_source.update_odometry(
      car_speed_sample(self.sm,time.monotonic()),trusted_position=position_valid,reaction_distance_m=reaction)
    if not self.camera_selection.valid and not self.camera_selection.pass_proven:
      if not position_valid:
        reason = 'localizer_unreliable'
      elif self.camera_index is None:
        reason = database_reason
      elif roads is None and self.camera_selection.reason != 'confirming_approach':
        reason = self.camera_osm_bridge.status
        if reason == 'ready':
          reason = 'offline_maps_loading'  # Worker completed after this tick captured snapshot=None.
      else:
        reason = self.camera_selection.reason
      self.camera_selection = replace(self.camera_selection, reason=reason)
    # Read existing downloaded mapd tiles only. The bridge does not download
    # data or use posted road limits; the camera database supplies the limit.
    self._set_camera_graph_status('offline_osm:' + self.camera_osm_bridge.status + ':' + self.camera_selection.reason)
    if self.camera_selection.valid:
      from openpilot.sunnypilot.mapd.speed_cameras import CameraMatch
      self.camera_control_match = CameraMatch(self.camera_selection.camera, self.camera_selection.distance_m, 0.)

  def get_speed_camera_control(self):
    # BaseMapData.publish refreshes both selections once through get_speed_camera.
    return self.camera_control_match

  def update_location(self) -> None:
    location = self.sm['liveLocationKalman']
    self.localizer_valid = ((location.status == log.LiveLocationKalman.Status.valid) and location.positionGeodetic.valid
                            and location.calibratedOrientationNED.valid and len(location.calibratedOrientationNED.value) >= 3
                            and math.isfinite(location.calibratedOrientationNED.value[2])
                            and len(location.positionGeodetic.value) >= 2
                            and all(math.isfinite(location.positionGeodetic.value[i]) for i in (0, 1))
                            and -90 <= location.positionGeodetic.value[0] <= 90
                            and -180 <= location.positionGeodetic.value[1] <= 180)
    self.localizer_valid = self.localizer_valid and self.sm.valid['liveLocationKalman'] and self.sm.alive['liveLocationKalman']
    position_time = self.sm.logMonoTime['liveLocationKalman'] / 1_000_000_000
    self.localizer_valid = bool(self.localizer_valid and position_time > 0 and
                                0 <= _llk_now_s() - position_time <= MAX_POSITION_AGE_S)

    if self.localizer_valid:
      self.last_bearing = math.degrees(location.calibratedOrientationNED.value[2]) % 360
      self.last_position = Coordinate(location.positionGeodetic.value[0], location.positionGeodetic.value[1])

    if self.last_position is None:
      return

    params = {
      "latitude": self.last_position.latitude,
      "longitude": self.last_position.longitude,
    }

    if self.last_bearing is not None:
      params['bearing'] = self.last_bearing

    self.mem_params.put("LastGPSPosition", json.dumps(params))

  def get_current_speed_limit(self) -> float:
    return float(self.mem_params.get("MapSpeedLimit") or 0.0)

  def get_current_road_name(self) -> str:
    return str(self.mem_params.get("RoadName") or "")

  def get_next_speed_limit_and_distance(self) -> tuple[float, float]:
    # Cameras are temporary targets on their own message fields. Feeding them
    # into road limits makes SLA retain the camera limit after passing it.
    next_speed_limit_section_str = self.mem_params.get("NextMapSpeedLimit")
    try:
      next_speed_limit_section = json.loads(next_speed_limit_section_str) if next_speed_limit_section_str else {}
    except (TypeError, ValueError, json.JSONDecodeError):
      next_speed_limit_section = {}
    if not isinstance(next_speed_limit_section, dict):
      next_speed_limit_section = {}
    next_speed_limit = next_speed_limit_section.get('speedlimit', 0.0)
    next_speed_limit_latitude = next_speed_limit_section.get('latitude')
    next_speed_limit_longitude = next_speed_limit_section.get('longitude')
    next_speed_limit_distance = 0.0

    if next_speed_limit_latitude and next_speed_limit_longitude:
      next_speed_limit_coordinates = Coordinate(next_speed_limit_latitude, next_speed_limit_longitude)
      next_speed_limit_distance = (self.last_position or Coordinate(0, 0)).distance_to(next_speed_limit_coordinates)

    return next_speed_limit, next_speed_limit_distance
