"""The rack curve of the short Caddy in the lateral feedforward: other cars are untouched, small demands barely change."""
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
from opendbc.car.volkswagen.interface import CarInterface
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


def test_number_for_the_short_caddy_only():
  assert lt.FF_CURVE == {CADDY: pytest.approx(0.36)}
  assert controller(CADDY)[0].ff_curve == pytest.approx(0.36)


@pytest.mark.parametrize("fingerprint", OTHERS)
def test_other_cars_bit_for_bit(fingerprint, monkeypatch):
  """The same ticks give the same bits as the old straight line `ff = accel - roll * g`, integrator included."""
  rng = np.random.default_rng(0)
  ticks = [(rng.uniform(-3, 3), rng.uniform(2, 35), rng.uniform(-.08, .08), rng.uniform(-3, 3)) for _ in range(300)]
  lac, vm = controller(fingerprint)
  assert lac.ff_curve == 0.0
  got = [step(lac, vm, *t) for t in ticks]
  seen = []
  original = lt.PIDController.update

  def spy(self, error, error_rate=0.0, speed=0.0, feedforward=0., freeze_integrator=False):
    seen.append(feedforward)
    return original(self, error, error_rate, speed, feedforward, freeze_integrator)

  monkeypatch.setattr(lt.PIDController, "update", spy)
  lac, vm = controller(fingerprint)
  again = [step(lac, vm, *t) for t in ticks]
  assert [t for t, _ in again] == [t for t, _ in got]
  for (accel, v, roll, _), feedforward, (_, log) in zip(ticks, seen, again, strict=True):
    desired = accel / v ** 2 * v ** 2
    friction = lt.get_friction(desired - log.actualLateralAccel, 0., lt.FRICTION_THRESHOLD, lac.torque_params)
    # actualLateralAccel is a float32 in the log, hence the tiny tolerance on the friction part only
    assert feedforward == pytest.approx(desired - roll * lt.ACCELERATION_DUE_TO_GRAVITY + friction, abs=1e-6)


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


def test_other_torque_tunes_are_separate():
  for name in ("latcontrol_torque_v0", "latcontrol_torque_v1", "nnlc/nnlc", "latcontrol_torque_jerk_aware"):
    assert "FF_CURVE" not in (ROOT / f"sunnypilot/selfdrive/controls/lib/{name}.py").read_text(encoding="utf-8")
