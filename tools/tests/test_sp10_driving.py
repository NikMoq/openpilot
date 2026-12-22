"""Taken from openpilot / sunnypilot 1.0: speed the model wants through the cruise buttons, curve speed fixes, navigation."""
import json
import math
import time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock  # noqa: TID251

import numpy as np
import pytest

pytest.importorskip("setproctitle", reason="runs in the pq35-model-port image")

from test_sp10_features import PARAMS, FakeParams, params  # noqa: F401

import cereal.messaging as messaging
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET
from openpilot.selfdrive.navigation import navd, providers
from openpilot.sunnypilot.selfdrive.controls.lib.model_speed import ModelSpeedControl
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control import map_controller, vision_controller

KPH = CV.KPH_TO_MS


# ---------------------------------------------------------------- model speed

class SpeedRig:
  def __init__(self, available=True, on=True):
    PARAMS["ModelSpeedControl"] = on
    self.ctl = ModelSpeedControl(available)

  def run(self, seconds, v, accel, cruise=90, lead=None, enabled=True, override=False, offset=0.0):
    sm = {'modelV2': NS(action=NS(desiredAcceleration=accel)),
          'radarState': NS(leadOne=NS(status=lead is not None, dRel=lead or 0.0))}
    limits = []
    for _ in range(round(seconds / DT_MDL)):
      self.ctl.update(sm, enabled, override, v * KPH, 0.0, cruise * KPH, offset)
      limits.append(None if self.ctl.output_v_target == V_CRUISE_UNSET else round(self.ctl.output_v_target / KPH))
    return limits


def test_model_speed_is_off_by_default_and_without_icbm():
  assert set(SpeedRig(on=False).run(5, 80, -2.0)) == {None}
  assert set(SpeedRig(available=False).run(5, 80, -2.0)) == {None}


def test_model_speed_lowers_the_set_speed_and_gives_it_back():
  rig = SpeedRig()
  limits = rig.run(3, 90, -1.0)
  assert limits[5] is None, "a short dip is not a slowdown"
  assert limits[-1] == 70  # 90 - 1.0 * 5 s * 3.6 = 72 -> 5 km/h steps
  back = rig.run(4, 80, 1.0)
  assert back[-1] is None and 70 in back


@pytest.mark.parametrize("wish, tau, cluster_error", [(60, 4.0, 0), (60, 2.5, 3), (45, 5.0, 4), (30, 3.0, 2), (62, 8.0, 3)])
def test_model_speed_settles_near_the_speed_the_model_wants(wish, tau, cluster_error):
  """Closed loop: the stock ACC follows the set speed (its speedometer shows more than the real speed), the model wants `wish`."""
  rig, v, limits = SpeedRig(), 90.0 - cluster_error, []
  for _ in range(round(90 / DT_MDL)):
    limits += rig.run(DT_MDL, v, float(np.clip((wish - v) * KPH / tau, -2.0, 1.0)))
    set_speed = (limits[-1] or 90) - cluster_error
    v += float(np.clip((set_speed - v) * KPH / 2.0, -1.5, 1.0)) * CV.MS_TO_KPH * DT_MDL
  assert abs(v - wish) <= 10
  assert min(x for x in limits if x) >= max(wish - 20, 30)
  settled = limits[round(40 / DT_MDL):]
  assert sum(a != b for a, b in zip(settled, settled[1:], strict=False)) <= 2, "does not keep pressing the buttons"


def test_model_speed_never_limits_an_acceleration_to_the_set_speed():
  rig = SpeedRig()
  for v in range(35, 90, 5):
    assert set(rig.run(1, v, 0.6)) == {None}


def test_model_speed_floor_is_the_stock_acc_minimum():
  assert SpeedRig().run(5, 40, -3.0)[-1] == 30


def test_model_speed_leaves_a_lead_to_the_stock_acc():
  rig = SpeedRig()
  assert set(rig.run(4, 80, -2.0, lead=40)) == {None}
  assert rig.run(4, 80, -2.0, lead=150)[-1] is not None


def test_model_speed_resets_when_the_driver_takes_over():
  rig = SpeedRig()
  assert rig.run(3, 90, -1.5)[-1] is not None
  assert rig.run(DT_MDL, 90, -1.5, override=True) == [None]
  assert rig.run(3, 90, -1.5)[-1] is not None
  assert rig.run(DT_MDL, 90, -1.5, enabled=False) == [None]


def test_model_speed_never_exceeds_the_driver():
  rig = SpeedRig()
  rig.run(3, 90, -1.0)
  assert set(rig.run(3, 60, 0.0, cruise=50)) == {None}, "the driver's lower speed wins"


# ---------------------------------------------------------------- curves

class GpsSM(dict):
  def __init__(self, latitude, longitude, fix=True, alive=True):
    super().__init__(gpsLocation=NS(latitude=latitude, longitude=longitude, hasFix=fix))
    self.data, self.alive = self, {'gpsLocation': alive}


def _map_control(monkeypatch):
  monkeypatch.setattr(map_controller, "Params", FakeParams)
  PARAMS["SmartCruiseControlMap"] = True
  lon = 40.0 / map_controller.R * 180.0 / math.pi
  PARAMS["MapTargetVelocities"] = json.dumps([{"latitude": 0.0, "longitude": lon, "velocity": 24.0}])
  return map_controller.SmartCruiseControlMap()


def test_map_curve_moderate(monkeypatch):
  scc = _map_control(monkeypatch)
  scc.update(GpsSM(0.0, 0.0), True, False, 25.0, 0.0, 30.0)
  assert scc.v_target == pytest.approx(24.0)


def test_map_curve_position_falls_back_to_mapd(monkeypatch):
  scc = _map_control(monkeypatch)
  PARAMS["LastGPSPosition"] = json.dumps({"latitude": 1.0, "longitude": 2.0})
  for sm in (GpsSM(0.0, 0.0, fix=False), GpsSM(0.0, 0.0, alive=False), None):
    assert scc.read_position(sm).latitude == 1.0
  assert scc.read_position(GpsSM(5.0, 6.0)).longitude == 6.0


def test_vision_curve_ignores_a_single_spike(monkeypatch):
  monkeypatch.setattr(vision_controller, "Params", FakeParams)
  PARAMS["SmartCruiseControlVision"] = True
  scc = vision_controller.SmartCruiseControlVision()
  rates = [1.0] * 33
  rates[-1] = 1.32
  model = NS(orientationRate=NS(z=rates), velocity=NS(x=[1.0] * 33), position=NS(x=[0.0] * 33))
  sm = {'modelV2': model, 'carState': NS(vCruise=90.0, vCruiseCluster=90.0), 'controlsState': NS(curvature=0.0)}
  for _ in range(3):
    scc.update(sm, True, False, 15.0, 0.0, 20.0)
  assert scc.max_pred_lat_acc < 1.32


# ---------------------------------------------------------------- navigation

METER = 1 / 111319.49079327358
OSRM = {'routes': [{'legs': [{'steps': [
  {'geometry': {'coordinates': [[0, 0], [0.001, 0]]}, 'distance': 111.2, 'duration': 10, 'name': 'Первая', 'maneuver': {'type': 'depart'}},
  {'geometry': {'coordinates': [[0.001, 0], [0.002, 0]]}, 'distance': 111.2, 'duration': 10, 'name': 'Тверская улица',
   'maneuver': {'type': 'turn', 'modifier': 'right'}},
  {'geometry': {'coordinates': [[0.002, 0]]}, 'distance': 0, 'duration': 0, 'name': '', 'maneuver': {'type': 'arrive', 'modifier': 'right'}},
]}]}]}


def answer(body, status=200):
  return NS(status_code=status, json=lambda: body)


def engine(position=(0.0, 0.0)):
  sm = mock.MagicMock()
  names = ('gpsLocation', 'gpsLocationExternal')
  sm.valid = dict.fromkeys(names, True)
  sm.logMonoTime = dict.fromkeys(names, 1)
  sm.recv_time = dict.fromkeys(names, time.monotonic())
  sm.__getitem__.return_value = NS(hasFix=True, longitude=position[0], latitude=position[1], bearingDeg=90.0)
  pm = mock.MagicMock()
  return navd.RouteEngine(sm, pm, params=FakeParams()), sm, pm


def sent(pm, service):
  return next((c.args[1] for c in reversed(pm.send.call_args_list) if c.args[0] == service), None)


@pytest.fixture(autouse=True)
def no_token(params, monkeypatch, tmp_path):  # noqa: F811
  monkeypatch.setenv("DIAG_ROOT", str(tmp_path))
  PARAMS["LanguageSetting"] = "main_ru"


def test_nav_route_and_instruction_through_osrm():
  nav, sm, pm = engine()
  PARAMS["NavDestination"] = {'latitude': 0.0, 'longitude': 0.002}
  with mock.patch('requests.get', return_value=answer(OSRM)) as get:
    nav.update()
  assert get.call_args.args[0].startswith(providers.OSRM_URL)
  msg = sent(pm, 'navInstruction')
  assert msg.valid
  assert (msg.navInstruction.maneuverPrimaryText, msg.navInstruction.maneuverSecondaryText) == ('Направо', 'Тверская улица')
  assert msg.navInstruction.maneuverModifier == 'right' and msg.navInstruction.showFull
  assert msg.navInstruction.maneuverDistance == pytest.approx(111.2, abs=0.5)
  assert msg.navInstruction.timeRemaining == pytest.approx(20, abs=0.1)
  assert len(sent(pm, 'navRoute').navRoute.coordinates) == 6
  nav.last_position = (0.00115, 0.0)  # past the turn
  nav.send_instruction()
  assert nav.step_idx == 1
  nav.send_instruction()
  assert sent(pm, 'navInstruction').navInstruction.maneuverPrimaryText == 'Вы на месте'


def test_nav_mapbox_is_first_and_osrm_covers_its_failure():
  providers.save_token("pk.test")
  assert providers.read_token() == "pk.test"
  steps = [{'geometry': {'coordinates': [[0, 0], [0.002, 0]]}, 'distance': 222, 'duration': 20, 'bannerInstructions': []}]
  with mock.patch('requests.get', return_value=answer({'routes': [{'legs': [{'steps': steps}]}]})) as get:
    assert providers.get_route((0, 0), (0.002, 0), 90, 'ru', "pk.test") == steps
    assert get.call_args.args[0].startswith("https://api.mapbox.com/")
  with mock.patch('requests.get', side_effect=[answer({}, 401), answer(OSRM)]):
    assert len(providers.get_route((0, 0), (0.002, 0), 90, 'ru', "pk.test")) == 3
  providers.save_token(None)
  assert providers.read_token() is None


def test_nav_errors_do_not_show_the_key():
  import requests
  with mock.patch('requests.get', side_effect=requests.ConnectionError("https://api.mapbox.com/?access_token=pk.secret")):
    with pytest.raises(OSError) as error:
      providers.mapbox_route((0, 0), (1, 1), 0, 'ru', 'pk.secret')
  assert 'secret' not in str(error.value) and error.value.__cause__ is None


def test_nav_reroutes_after_leaving_the_route_but_not_in_a_tunnel():
  nav, sm, _ = engine()
  PARAMS["NavDestination"] = {'latitude': 0.0, 'longitude': 0.002}
  with mock.patch('requests.get', return_value=answer(OSRM)) as get:
    nav.update()
    nav.recompute_hold = 0
    sm.__getitem__.return_value = NS(hasFix=True, longitude=0.0005, latitude=100 * METER, bearingDeg=0.0)
    for _ in range(navd.REROUTE_COUNTER_MIN):
      nav.update()
    assert get.call_count == 1
    nav.update()
    assert get.call_count == 2
    sm.__getitem__.return_value = NS(hasFix=False, longitude=0.0, latitude=0.0, bearingDeg=0.0)
    for _ in range(30):
      nav.update()
    assert get.call_count == 2


def test_nav_retries_without_internet_and_stops_when_cleared():
  nav, _, pm = engine()
  PARAMS["NavDestination"] = {'latitude': 0.0, 'longitude': 0.002}
  with mock.patch('requests.get', return_value=answer({}, 503)) as get:
    for _ in range(navd.RECOMPUTE_HOLD * 2 + 1):
      nav.update()
    assert get.call_count == 3, "one request every 10 s"
    assert not sent(pm, 'navInstruction').valid
  with mock.patch('requests.get', return_value=answer(OSRM)):
    for _ in range(navd.RECOMPUTE_HOLD):
      nav.update()
  assert sent(pm, 'navInstruction').valid
  del PARAMS["NavDestination"]
  nav.update()
  assert not sent(pm, 'navInstruction').valid and nav.route is None


def test_nav_address_from_the_latin_keyboard():
  nav, _, _ = engine()
  PARAMS["NavDestination"] = {'query': 'tverskaya 1'}
  place = {'features': [{'geometry': {'coordinates': [0.002, 0.0]}, 'properties': {'city': 'Москва', 'street': 'Тверская улица', 'housenumber': '1'}}]}
  with mock.patch('requests.get', side_effect=[answer(place), answer(OSRM)]) as get:
    nav.update()
    assert get.call_args.kwargs['params']['q'] == 'тверская 1'
    assert PARAMS["NavDestination"] == {'latitude': 0.0, 'longitude': 0.002, 'name': 'Москва, Тверская улица, 1'}
    nav.update()
  assert nav.route is not None


def test_nav_unknown_address_is_reported_once():
  nav, _, _ = engine()
  PARAMS["NavDestination"] = {'query': 'нет такого'}
  with mock.patch('requests.get', side_effect=[answer({'features': []}), answer([])]):
    nav.update()
    nav.update()
  assert PARAMS["NavDestination"] == {'error': 'not_found', 'name': 'нет такого'}


def test_nav_coordinates_need_no_search():
  with mock.patch('requests.get') as get:
    assert providers.find_address("55.7558, 37.6173") == {'latitude': 55.7558, 'longitude': 37.6173, 'name': "55.7558, 37.6173"}
    get.assert_not_called()
  assert providers.parse_coordinates("Ленина 5") is None and providers.parse_coordinates("95.0, 10.0") is None


def test_nav_reads_no_car_state():
  source = [Path(module.__file__).read_text(encoding='utf-8') for module in (navd, providers)]
  assert not any('carState' in text for text in source), "carState has no free reader"


def test_route_geometry():
  path = np.array([[0, 0], [0, 200 * METER], [200 * METER, 200 * METER]])
  along, lateral = navd.along_path(path, (3 * METER, 100 * METER))
  assert along == pytest.approx(100, abs=0.5) and lateral == pytest.approx(3, abs=0.1)
  assert messaging.new_message('navInstruction') is not None
