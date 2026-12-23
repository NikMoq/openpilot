"""Functions taken from openpilot / sunnypilot 1.0: Blendful, camera offset, road edge, torque tunes, planner helpers."""
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock  # noqa: TID251

import numpy as np
import pytest

pytest.importorskip("setproctitle", reason="runs in the pq35-model-port image")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/tests"))
sys.path.insert(0, str(ROOT))
if "openpilot" not in sys.modules:
  _ns = types.ModuleType("openpilot")
  _ns.__path__ = [str(ROOT)]
  sys.modules["openpilot"] = _ns
from test_model_port_cpu import _stub_msgq

_stub_msgq()
PARAMS: dict = {}


class FakeParams:
  def __init__(self, *_):
    pass

  def get(self, key, block=False, return_default=False):
    defaults = {"BlinkerMinLateralControlSpeed": 30, "BlinkerLateralReengageDelay": 0, "CameraOffset": 0.0, "LaneTurnValue": 19.0}
    return PARAMS.get(key, defaults.get(key) if return_default else None)

  def get_bool(self, key, block=False):
    return bool(PARAMS.get(key, False))

  def put(self, key, value):
    PARAMS[key] = value

  put_bool = put_nonblocking = put_bool_nonblocking = put

  def remove(self, key):
    PARAMS.pop(key, None)


sys.modules['openpilot.common.params_pyx'].Params = FakeParams

from cereal import car, custom, log
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.modeld_v2.blendful import X_IDXS, Blendful
from openpilot.sunnypilot.modeld_v2.camera_offset_helper import CameraOffsetHelper
from openpilot.sunnypilot.selfdrive.controls.lib.blinker_pause_lateral import BlinkerPauseLateral
from openpilot.sunnypilot.selfdrive.controls.lib.relc import RoadEdgeLaneChangeController
from openpilot.sunnypilot.selfdrive.controls.lib.stop_hold import StopHold
from openpilot.selfdrive.controls.lib import desire_helper as dh


@pytest.fixture(autouse=True)
def params(monkeypatch):
  PARAMS.clear()
  import openpilot.common.params as cp
  for name, module in list(sys.modules.items()):
    if name.startswith(("openpilot.sunnypilot", "openpilot.selfdrive.controls")) and hasattr(module, "Params"):
      monkeypatch.setattr(module, "Params", FakeParams)
  monkeypatch.setattr(cp, "Params", FakeParams)
  return PARAMS


def model_output(center=0.0, prob=0.95):
  """Straight road, 3.6 m lane whose center is `center` meters to the right of the car, plan straight ahead."""
  lines = np.zeros((1, 4, 33, 2))
  for i, off in enumerate((-5.4, -1.8, 1.8, 5.4)):
    lines[0, i, :, 0] = center + off
  logits = np.zeros((1, 8))
  logits[0, 1::2] = prob
  plan = np.zeros((1, 33, 15))
  plan[0, :, 0] = X_IDXS
  return {'lane_lines': lines, 'lane_lines_stds': np.full_like(lines, 0.05), 'lane_lines_prob': logits, 'plan': plan}


def run_blendful(out, enabled=True, active=True, v_ego=20., seconds=6):
  b = Blendful()
  return b, [b.update(out, v_ego, active, 0.0, enabled=enabled) for _ in range(int(seconds / DT_MDL))]


def test_blendful_pulls_to_the_lane_center():
  right, left, mid = (run_blendful(model_output(c))[1][-1] for c in (0.4, -0.4, 0.0))
  assert right > 1e-6 and left == pytest.approx(-right, rel=1e-6)
  assert abs(mid) < 1e-9
  assert abs(right) * 20 ** 2 < 0.5, "stays far below the steering limits"


def test_blendful_does_nothing_when_off_inactive_slow_or_without_lines():
  assert run_blendful(model_output(0.4), enabled=False)[1][-1] == 0.0
  assert run_blendful(model_output(0.4), active=False)[1][-1] == 0.0
  assert run_blendful(model_output(0.4), v_ego=3.)[1][-1] == 0.0
  assert abs(run_blendful(model_output(0.4, prob=0.0))[1][-1]) < 1e-9


def test_blendful_message():
  b, _ = run_blendful(model_output(0.4))
  msg = custom.ModelDataV2SP.new_message()
  b.fill(msg)
  assert msg.blendfulCurvature == pytest.approx(b.curvature) and msg.blendfulLeftProb > 0.5


def test_camera_offset_shifts_the_road_and_not_the_horizon():
  shear = CameraOffsetHelper.apply_camera_offset(np.eye(3, dtype=np.float32), 1.22, 0.1, 600.)
  assert (shear @ [900., 600., 1.])[0] == pytest.approx(900., abs=1e-2)
  assert (shear @ [900., 1000., 1.])[0] == pytest.approx(900. + 0.1 / 1.22 * 400, abs=1e-2)
  assert np.array_equal(CameraOffsetHelper.apply_camera_offset(np.eye(3, dtype=np.float32), 1.22, 0.0, 600.), np.eye(3))


def test_camera_offset_rejects_a_bad_value(params):
  params["CameraOffset"] = 4.0
  helper = CameraOffsetHelper()
  helper.load_offset(FakeParams())
  assert helper.camera_offset == 0.0 and params["CameraOffset"] == 0.0


def relc_update(relc, seconds, left_edge=0.1, left_line=0.0, v=20.):
  edges = [NS(y=[-2.0]), NS(y=[6.0])]
  for _ in range(int(seconds / DT_MDL)):
    relc.update([left_edge, 2.0], [left_line, 0.9, 0.9, 0.9], v, edges)


def test_road_edge_blocks_only_when_enabled(params):
  relc = RoadEdgeLaneChangeController()
  relc_update(relc, 3)
  assert not relc.left_edge_detected
  params["RoadEdgeLaneChangeEnabled"] = True
  relc = RoadEdgeLaneChangeController()
  relc_update(relc, 3)
  assert relc.left_edge_detected and not relc.right_edge_detected
  relc_update(relc, 1, left_line=0.9)
  assert not relc.left_edge_detected, "a lane to the left frees the change"


def lane_change(edge, torque=0.0, seconds=6, timer=1):
  PARAMS.update(AutoLaneChangeTimer=timer, LaneTurnValue=19.0)
  with mock.patch.object(dh.LaneTurnController, "update_params", lambda self: None):
    helper = dh.DesireHelper()
    cs = car.CarState.new_message(vEgo=25., leftBlinker=True, steeringPressed=torque != 0, steeringTorque=torque)
    helper.update(car.CarState.new_message(vEgo=25.), True, 0.0)
    for _ in range(int(seconds / DT_MDL)):
      helper.update(cs, True, 0.5, edge, False)
      if helper.lane_change_state == log.LaneChangeState.laneChangeStarting:
        return True
  return False


def test_automatic_lane_change_waits_at_a_road_edge():
  assert lane_change(edge=False)
  assert not lane_change(edge=True)
  assert lane_change(edge=True, torque=100.), "a nudge still starts it"


def test_blinker_delay(params):
  params.update(BlinkerPauseLateralControl=True, IsMetric=True, BlinkerLateralReengageDelay=2)
  bpl = BlinkerPauseLateral()
  bpl.get_params()
  on, off = car.CarState.new_message(vEgo=5., leftBlinker=True), car.CarState.new_message(vEgo=5.)
  assert bpl.update(on)
  paused = [bpl.update(off) for _ in range(300)]
  assert 195 <= sum(paused) <= 205 and not paused[-1]


def test_stop_hold_ignores_a_short_release():
  hold = StopHold()
  assert hold.update(True) and hold.update(False) and not hold.update(False)


@pytest.mark.parametrize("version", [0, 1])
def test_torque_tunes_steer_towards_the_target(version):
  from importlib import import_module
  module = import_module(f"openpilot.sunnypilot.selfdrive.controls.lib.latcontrol_torque_v{version}")
  tuning = car.CarParams.LateralTorqueTuning.new_message(latAccelFactor=5.2, latAccelOffset=0., friction=0.1, kf=1., kp=1., ki=0.1)
  cp = car.CarParams.new_message(steerLimitTimer=0.4)
  cp.lateralTuning.torque = tuning
  cp = cp.as_reader()
  ci = NS(torque_from_lateral_accel=lambda: lambda a, t: a / t.latAccelFactor,
          lateral_accel_from_torque=lambda: lambda tq, t: tq * t.latAccelFactor)
  ext = NS(update_override_torque_params=lambda *_: False, update_limits=lambda: None, update=lambda *a: (a[5], a[-1]))
  vm = NS(calc_curvature=lambda sa, u, roll: sa / 40.)
  lp = NS(angleOffsetDeg=0., roll=0.)
  cs = car.CarState.new_message(vEgo=20.)
  with mock.patch.object(module, "LatControlTorqueExt", lambda *_: ext):
    results = {}
    for curvature in (0.004, -0.004, 0.0):
      lac = module.LatControlTorque(cp, None, ci, 0.01)
      lac.lat_delay = 0.4
      for _ in range(200):
        torque, _, state = lac.update(True, cs, vm, lp, False, curvature, None, False)
      results[curvature] = torque
      assert state.version == version and np.isfinite(torque) and abs(torque) <= 1.0
    assert results[0.004] < -0.1 and results[-0.004] == pytest.approx(-results[0.004]) and abs(results[0.0]) < 1e-6
    assert lac.update(False, cs, vm, lp, False, 0.004, None, False)[0] == 0.0


def test_planner_follows_the_lowest_of_lead_cruise_and_model():
  from openpilot.selfdrive.controls.lib.curve_speed import CurveSpeed
  from openpilot.selfdrive.controls.lib.accel_boost import get_accel_boost
  t = np.linspace(0, 10, 33)
  straight = NS(position=NS(t=t), velocity=NS(x=np.full(33, 25.)), orientationRate=NS(z=np.zeros(33)))
  curve = NS(position=NS(t=t), velocity=NS(x=np.full(33, 25.)), orientationRate=NS(z=np.full(33, 0.2)))
  speed = CurveSpeed(DT_MDL)
  assert speed.update(straight, 0.0) == 0.0
  assert min(speed.update(curve, 0.0) for _ in range(40)) == pytest.approx(-0.5)
  assert get_accel_boost(log.LongitudinalPersonality.relaxed) == (0.0, 0.0)


def test_menu_only_offers_known_params():
  """Every new switch in the menu has its parameter, and the removed modes are gone from both."""
  keys = (ROOT / "common/params_keys.h").read_text(encoding="utf-8")
  ui = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "selfdrive/ui").rglob("*.cc"))
  for name in ("Blendful", "CameraOffset", "RoadEdgeLaneChangeEnabled", "BlinkerLateralReengageDelay", "LateralJerkTorqueController",
               "TorqueControlTune", "ScreenSaverEnabled", "ScreenSaverTimeout", "TorqueBar", "RocketFuel", "InitialCruiseSpeedKph",
               "LateralManeuverMode", "ShowDebugInfo"):
    assert f'"{name}"' in keys and f'"{name}"' in ui, name
  for name in ("ExperimentalMode", "ExperimentalModeConfirmed", "DynamicExperimentalControl"):
    assert f'"{name}"' not in keys and f'"{name}"' not in ui, name


class FakeSolver:
  """The real MPC solver is an ARM64 library: this one keeps the current speed, enough to run the planner around it."""
  def __init__(self, *_):
    self.x0 = np.zeros(3)

  def set(self, i, name, value):
    pass

  def constraints_set(self, i, name, value):
    self.x0 = np.array(value)

  def solve(self):
    return 0

  def get(self, i, name):
    from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import T_IDXS
    return np.array([self.x0[1] * T_IDXS[i], self.x0[1], 0.]) if name == 'x' else np.zeros(1)

  def get_stats(self, _):
    return [0.001]

  reset = cost_set = lambda *_: None


class SM(dict):
  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    self.logMonoTime = dict.fromkeys(self, 1)

  def all_checks(self, service_list=None):
    return True


def run_planner(monkeypatch, *, op_long, model_accel=0.0, model_stop=False, v_cruise=100., extra=None, frames=100):
  name = 'openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.c_generated_code.acados_ocp_solver_pyx'
  parent = types.ModuleType(name.rsplit('.', 1)[0])
  parent.__path__ = []
  monkeypatch.setitem(sys.modules, parent.__name__, parent)
  monkeypatch.setitem(sys.modules, name, types.SimpleNamespace(AcadosOcpSolverCython=FakeSolver))
  monkeypatch.setitem(sys.modules, 'casadi', types.SimpleNamespace(SX=None, vertcat=None))  # only used to generate the solver
  from openpilot.selfdrive.controls.lib import longitudinal_planner as lp
  from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib import long_mpc
  monkeypatch.setattr(long_mpc, 'AcadosOcpSolverCython', FakeSolver)
  monkeypatch.setattr(lp.LongitudinalPlannerSP, '__init__', lambda self, *_: self.__dict__.update(stop_hold=StopHold()))
  monkeypatch.setattr(lp.LongitudinalPlannerSP, 'update', lambda self, sm: None)
  monkeypatch.setattr(lp.LongitudinalPlannerSP, 'update_targets', lambda self, sm, v, a, cruise: (cruise, a))
  monkeypatch.setattr(lp.LongitudinalPlannerSP, 'publish_longitudinal_plan_sp', lambda self, sm, pm: None)
  cp = car.CarParams.new_message(openpilotLongitudinalControl=op_long, longitudinalActuatorDelay=0.2)
  planner = lp.LongitudinalPlanner(cp, None, init_v=20.)
  t = np.linspace(0, 10, 33).tolist()
  model = log.ModelDataV2.new_message(position=dict(t=t, x=[20. * x for x in t]), velocity=dict(x=[20.] * 33), orientationRate=dict(z=[0.] * 33),
                                      action=dict(desiredAcceleration=model_accel, shouldStop=model_stop),
                                      leadsV3=[dict(a=[0.] * 6)] * 3)
  sm = SM(carState=car.CarState.new_message(vEgo=20., vCruise=v_cruise), selfdriveState=log.SelfdriveState.new_message(enabled=True),
          controlsState=log.ControlsState.new_message(longControlState='pid'), radarState=log.RadarState.new_message(),
          modelV2=model, liveParameters=log.LiveParametersData.new_message())
  sm.update(extra or {})
  if extra:
    from openpilot.sunnypilot.selfdrive.controls.lib.lead_launch import LeadLaunch
    from openpilot.sunnypilot.selfdrive.controls.lib.stop_behind import StopBehind
    planner.openpilot_longitudinal, planner.lead_launch, planner.stop_behind, planner.source = True, LeadLaunch(), StopBehind(), None
  for _ in range(frames):
    planner.update(sm)
  sent = {}
  planner.publish(sm, NS(send=lambda service, msg: sent.update({service: msg})))
  return sent['longitudinalPlan'].longitudinalPlan


def test_planner_runs_and_lets_the_model_brake(monkeypatch):
  braking = run_planner(monkeypatch, op_long=True, model_accel=-2.0, model_stop=True)
  assert braking.aTarget == pytest.approx(-2.0, abs=0.35) and braking.longitudinalPlanSource == 'e2e' and braking.shouldStop
  slower_cruise = run_planner(monkeypatch, op_long=True, model_accel=1.0, v_cruise=60.)
  assert slower_cruise.aTarget < 0 and slower_cruise.longitudinalPlanSource == 'cruise'
  assert not slower_cruise.fcw and not slower_cruise.hasLead and slower_cruise.allowThrottle


@pytest.mark.parametrize(("lead", "model_accel", "model_stop", "goes"), [
  (dict(vLead=1.5, aLeadK=0.5), 0.2, False, True),
  (dict(vLead=1.5, aLeadK=0.5), 0.2, True, False),     # the model holds the car: a red light, a pedestrian
  (dict(vLead=1.5, aLeadK=0.5), -0.2, False, False),
  (dict(vLead=1.5, aLeadK=-0.6), 0.2, False, False)])
def test_planner_drives_off_with_the_car_ahead(monkeypatch, lead, model_accel, model_stop, goes):
  plan = run_planner(monkeypatch, op_long=True, model_accel=model_accel, model_stop=model_stop, extra=dict(
    carState=car.CarState.new_message(vEgo=0., standstill=True, vCruise=40.),
    radarState=log.RadarState.new_message(leadOne=dict(status=True, dRel=3.2, modelProb=0.99, **lead)),
    carControl=car.CarControl.new_message(longActive=True),
    carStateSP=custom.CarStateSP.new_message(radarGapStep=2, radarGapLevel=1)), frames=300)
  if goes:
    assert plan.aTarget > 0.7 and not plan.shouldStop
  else:
    assert plan.aTarget < 0.5


def test_planner_pulls_up_to_a_stopped_car(monkeypatch):
  plans = []
  for step in (2, 4):
    lead = dict(status=True, dRel=4.2, vLead=0.0, modelProb=0.99)
    plans.append(run_planner(monkeypatch, op_long=True, model_accel=-0.1, model_stop=True, extra=dict(
      carState=car.CarState.new_message(vEgo=0., standstill=True, vCruise=40.),
      radarState=log.RadarState.new_message(leadOne=lead),
      carControl=car.CarControl.new_message(longActive=True),
      carStateSP=custom.CarStateSP.new_message(radarGapStep=step, radarGapLevel=1)), frames=60))
  near, far = plans
  assert near.shouldStop and near.aTarget <= 0.
  assert not far.shouldStop and far.aTarget > 0.3 and far.longitudinalPlanSource == "lead0"


@pytest.mark.parametrize(("v", "a", "step", "source"), [(2.0, -0.6, 4, "lead0"), (2.0, -0.6, 0, "e2e"), (8.0, -0.6, 4, "e2e")])
def test_planner_stops_behind_a_standing_car_by_the_radar(monkeypatch, v, a, step, source):
  """5.4 m by the camera, about 6.5 by the radar. Without its target or above 5 m/s the usual plan brakes as the model asks"""
  plan = run_planner(monkeypatch, op_long=True, model_accel=-1.2, extra=dict(
    carState=car.CarState.new_message(vEgo=v, aEgo=a, vCruise=40.),
    radarState=log.RadarState.new_message(leadOne=dict(status=True, dRel=5.4, vLead=0.0, modelProb=0.99)),
    carControl=car.CarControl.new_message(longActive=True),
    carStateSP=custom.CarStateSP.new_message(radarGapStep=step, radarGapLevel=1)), frames=8)
  assert plan.longitudinalPlanSource == source and not plan.shouldStop
  assert -1.0 < plan.aTarget < -0.2 if source == "lead0" else plan.aTarget == pytest.approx(-1.2, abs=0.35)


def test_planner_runs_with_the_stock_acc(monkeypatch):
  plan = run_planner(monkeypatch, op_long=False)
  assert np.isfinite(plan.aTarget) and len(plan.speeds) == len(plan.accels) > 0
