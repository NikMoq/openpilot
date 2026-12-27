"""The rack curve of the short Caddy in the lateral feedforward, described by the car: same bits as the first version (50518f8), other cars untouched."""
import math
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

pytest.importorskip("setproctitle", reason="runs in the pq35-model-port image")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "opendbc_repo"))
if "openpilot" not in sys.modules:
  _ns = types.ModuleType("openpilot")
  _ns.__path__ = [str(ROOT)]
  sys.modules["openpilot"] = _ns


class FakeParams:
  def __init__(self, *_):
    pass

  def get(self, key, block=False, return_default=False):
    return None

  def get_bool(self, key, block=False):
    return False


try:
  import openpilot.common.params  # noqa: F401
except ImportError:
  _params = types.ModuleType("openpilot.common.params")
  _params.Params = FakeParams
  sys.modules["openpilot.common.params"] = _params

from cereal import car
from opendbc.car.vehicle_model import VehicleModel
from opendbc.car.volkswagen.interface import NON_LINEAR_TORQUE_PARAMS, CarInterface
from openpilot.common.pid import PIDController
from openpilot.selfdrive.controls.lib import latcontrol_torque as lt
from openpilot.sunnypilot.selfdrive.controls.lib.nnlc.helpers import MOCK_MODEL_PATH

CADDY = "VOLKSWAGEN_CADDY_10_20"
MAXI = "VOLKSWAGEN_CADDY_MAXI_10_20"
OTHERS = [MAXI, "VOLKSWAGEN_PASSAT_NMS", "VOLKSWAGEN_SHARAN_MK2", "TOYOTA_PRIUS", ""]
CP_SP = NS(neuralNetworkLateralControl=NS(model=NS(path=MOCK_MODEL_PATH)))


@pytest.fixture(autouse=True)
def no_params(monkeypatch):
  for name, module in list(sys.modules.items()):
    if name.startswith(("openpilot.sunnypilot", "openpilot.selfdrive.controls")) and hasattr(module, "Params"):
      monkeypatch.setattr(module, "Params", FakeParams)


def controller(fingerprint):
  cp = car.CarParams.new_message(carFingerprint=fingerprint, mass=1526., rotationalInertia=2575., wheelbase=2.682, centerToFront=1.207,
                                 tireStiffnessFront=183848., tireStiffnessRear=237785., steerRatio=15.6, steerLimitTimer=0.4,
                                 steerActuatorDelay=0.2)
  cp.lateralTuning.torque = car.CarParams.LateralTorqueTuning.new_message(latAccelFactor=5.5, friction=0.05, kp=1., ki=0.3, kf=1.)
  cp = cp.as_reader()
  ci = NS(torque_from_lateral_accel=lambda: lambda a, t: a / float(t.latAccelFactor),
          lateral_accel_from_torque=lambda: lambda u, t: u * float(t.latAccelFactor),
          get_linear_lateral_accel_function=CarInterface.get_linear_lateral_accel_function,
          torque_from_lateral_accel_in_torque_space=lambda: CarInterface.torque_from_lateral_accel_linear_in_torque_space)
  return lt.LatControlTorque(cp, CP_SP, ci), VehicleModel(cp)


def step(lac, vm, accel, v=20., roll=0., measured=None):
  """One tick with the wheel exactly on target unless `measured` says otherwise. Returns (torque, log)."""
  curvature = accel / v ** 2
  angle = -math.degrees(vm.get_steer_from_curvature((accel if measured is None else measured) / v ** 2, v, -roll))
  cs = NS(vEgo=v, aEgo=0., steeringAngleDeg=angle, steeringRateDeg=0., steeringPressed=False)
  torque, _, log = lac.update(True, cs, vm, NS(angleOffsetDeg=0., roll=roll), False, curvature, None, False)
  return torque, log


def ff(fingerprint, accel, **kwargs):
  return step(*controller(fingerprint), accel, **kwargs)[1].f


class First:
  """The controller of 50518f8 with the curve inside, written out: the reference the car description has to match bit for bit."""
  FF_CURVE = {"VOLKSWAGEN_CADDY_10_20": 0.36}
  FF_CURVE_SPEED = [30. / 3.6, 40. / 3.6]

  def __init__(self, fingerprint, tune):
    self.tune = tune
    self.ff_curve = self.FF_CURVE.get(fingerprint, 0.)
    self.pid = PIDController(tune.kp, tune.ki, k_f=tune.kf)
    self.pid.set_limits(tune.latAccelFactor, -tune.latAccelFactor)

  def update(self, cs, vm, params, limited, desired_curvature):
    actual_curvature = -vm.calc_curvature(math.radians(cs.steeringAngleDeg - params.angleOffsetDeg), cs.vEgo, params.roll)
    roll_compensation = params.roll * lt.ACCELERATION_DUE_TO_GRAVITY
    desired, actual = desired_curvature * cs.vEgo ** 2, actual_curvature * cs.vEgo ** 2
    low_speed_factor = np.interp(cs.vEgo, [0, 10, 20, 30], [15, 13, 10, 5]) ** 2
    # float32: the controller reads the error back from its log message
    error = float(np.float32(desired + low_speed_factor * desired_curvature - (actual + low_speed_factor * actual_curvature)))
    ff = desired - roll_compensation
    if self.ff_curve:
      ff_curve = self.ff_curve * float(np.interp(cs.vEgo, self.FF_CURVE_SPEED, [0., 1.]))
      ff = desired / (1. + ff_curve * abs(desired)) - roll_compensation
    ff -= self.tune.latAccelOffset
    ff += lt.get_friction(desired - actual, 0., lt.FRICTION_THRESHOLD, self.tune)
    accel = self.pid.update(error, feedforward=ff, speed=cs.vEgo, freeze_integrator=limited or cs.steeringPressed or cs.vEgo < 5)
    return -accel / self.tune.latAccelFactor


def compare(fingerprint, ticks, tune=(5.5, 0.05, 0.)):
  """Runs both controllers through the same ticks, returns the number of ticks with different torque bits."""
  lac, vm = controller(fingerprint)
  lac.update_live_torque_params(tune[0], tune[1], tune[2])
  first = First(fingerprint, lac.torque_params)
  different = 0
  for accel, v, roll, error, limited, pressed in ticks:
    curvature = accel / v ** 2
    angle = -math.degrees(vm.get_steer_from_curvature((accel - error) / v ** 2, v, -roll))
    cs = NS(vEgo=v, aEgo=0., steeringAngleDeg=angle, steeringRateDeg=0., steeringPressed=pressed)
    params = NS(angleOffsetDeg=0., roll=roll)
    different += lac.update(True, cs, vm, params, limited, curvature, None, False)[0] != first.update(cs, vm, params, limited, curvature)
  return different


def test_number_for_the_short_caddy_only():
  assert NON_LINEAR_TORQUE_PARAMS == {CADDY: pytest.approx(0.36)}


def test_common_controller_names_no_car():
  source = (ROOT / "selfdrive/controls/lib/latcontrol_torque.py").read_text(encoding="utf-8")
  assert "CADDY" not in source.upper() and "carFingerprint" not in source


@pytest.mark.parametrize("fingerprint", [CADDY, *OTHERS])
@pytest.mark.parametrize("tune", [(5.5, 0.05, 0.), (4.6, 0.055, -0.08)])
def test_grid_bit_for_bit(fingerprint, tune):
  """Speed, demand, road roll and error on a grid: same torque as 50518f8, also with learned parameters."""
  grid = [(a, kph / 3.6, roll, e, False, False)
          for kph in (3., 10., 20., 29.9, 30., 31., 33., 35., 38., 40., 40.1, 50., 70., 90., 130.)
          for a in np.linspace(-3., 3., 25) for roll in (-0.06, -0.02, 0., 0.03, 0.06) for e in (-0.6, -0.1, 0., 0.05, 0.4)]
  assert len(grid) > 9000 and compare(fingerprint, grid, tune) == 0


@pytest.mark.parametrize("fingerprint", [CADDY, *OTHERS])
def test_random_drive_bit_for_bit(fingerprint):
  rng = np.random.default_rng(0)
  ticks = [(rng.uniform(-3, 3), rng.uniform(1, 40), rng.uniform(-.08, .08), rng.uniform(-1, 1), rng.random() < .1, rng.random() < .1) for _ in range(5000)]
  assert compare(fingerprint, ticks) == 0


def test_small_demands_barely_change():
  for accel in (0.02, 0.05, 0.1):
    assert ff(CADDY, accel) == pytest.approx(accel, rel=0.036)
  assert ff(CADDY, 0.0) == pytest.approx(0.0, abs=1e-6)


def test_hard_curves_ask_for_less():
  assert ff(CADDY, 1.0) == pytest.approx(1.0 / 1.36, abs=1e-3)
  assert ff(CADDY, 2.0) == pytest.approx(2.0 / 1.72, abs=1e-3)


def test_straight_line_below_30_kph():
  """Junctions and yard turns keep the torque they had."""
  for kph in (5., 15., 25., 30.):
    for accel in (0.5, 1.5, 3.0):
      assert ff(CADDY, accel, v=kph / 3.6) == ff(MAXI, accel, v=kph / 3.6)


def test_fades_in_without_a_step():
  values = np.array([ff(CADDY, 2.0, v=kph / 3.6) for kph in np.arange(28., 42.01, 0.1)])
  assert np.diff(values).max() < 1e-5, "never asks for more as the speed rises"
  assert np.abs(np.diff(values)).max() < 0.02
  assert values[0] == pytest.approx(2.0, abs=1e-4) and values[-1] == pytest.approx(2.0 / 1.72, abs=1e-3)


def test_symmetric():
  for accel in (0.1, 0.7, 1.5, 3.0):
    assert ff(CADDY, -accel) == pytest.approx(-ff(CADDY, accel), abs=1e-5)


def test_continuous_and_rising():
  accels = np.arange(-3.0, 3.0001, 0.01)
  values = np.array([ff(CADDY, a) for a in accels])
  slope = np.diff(values) / 0.01
  assert slope.min() > 0.2 and slope.max() < 1.01
  assert np.abs(np.diff(slope)).max() < 0.02, "no kink, also not through zero"


def test_roll_is_not_bent():
  """The road roll is taken off after the curve, as before."""
  for accel in (0.0, 1.5):
    assert ff(CADDY, accel, roll=0.05) - ff(CADDY, accel) == pytest.approx(-0.05 * lt.ACCELERATION_DUE_TO_GRAVITY, abs=1e-4)


def test_feedback_is_untouched():
  """The curve depends on the demand only: the same error gives the same P on both cars."""
  for error in (-0.5, 0.2, 0.5):
    assert step(*controller(CADDY), 1.0, measured=1.0 - error)[1].p == step(*controller(MAXI), 1.0, measured=1.0 - error)[1].p


def test_log_adds_up():
  torque, log = step(*controller(CADDY), 1.5, measured=1.3)
  assert -torque == pytest.approx((log.p + log.i + log.d + log.f) / 5.5, abs=1e-6)

