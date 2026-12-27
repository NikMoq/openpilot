"""torqued with a rack that is not linear: it learns latAccelFactor, offset and friction of the car's own curve, on the short Caddy as well."""
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

pytest.importorskip("setproctitle", reason="runs in the pq35-model-port image")

ROOT = Path(__file__).resolve().parents[2]
for _path in ("tools/tests", "opendbc_repo", ""):
  sys.path.insert(0, str(ROOT / _path))
if "openpilot" not in sys.modules:
  _ns = types.ModuleType("openpilot")
  _ns.__path__ = [str(ROOT)]
  sys.modules["openpilot"] = _ns
from test_model_port_cpu import _stub_msgq

_stub_msgq()
_transformations = sys.modules["openpilot.common.transformations.transformations"]
_transformations.rot2euler_single = lambda rot: np.array([np.arctan2(rot[2, 1], rot[2, 2]), -np.arcsin(rot[2, 0]), np.arctan2(rot[1, 0], rot[0, 0])])

from cereal import car, log
from opendbc.car.car_helpers import interfaces
from opendbc.car.interfaces import CarInterfaceBase
from opendbc.car.volkswagen.values import CAR
from openpilot.selfdrive.locationd import torqued
from openpilot.sunnypilot.selfdrive.locationd import torqued_ext

CADDY = CAR.VOLKSWAGEN_CADDY_10_20
MAXI = CAR.VOLKSWAGEN_CADDY_MAXI_10_20
PARAMS: dict = {}


class FakeParams:
  def __init__(self, *_):
    pass

  def get(self, key, block=False, return_default=False):
    return PARAMS.get(key)

  def get_bool(self, key, block=False):
    return bool(PARAMS.get(key, False))

  def remove(self, key):
    PARAMS.pop(key, None)


@pytest.fixture(autouse=True)
def params(monkeypatch):
  PARAMS.clear()
  np.random.seed(0)
  for module in (torqued, torqued_ext):
    monkeypatch.setattr(module, "Params", FakeParams)


def car_params(platform=CADDY, laf=5.5, friction=0.05):
  cp = car.CarParams.new_message(brand="volkswagen", carFingerprint=str(platform), flags=int(CAR(platform).config.flags))
  cp.lateralTuning.torque = car.CarParams.LateralTorqueTuning.new_message(latAccelFactor=laf, friction=friction, kp=1., ki=0.3, kf=1.)
  return cp.as_reader()


def drive(estimator, laf, friction, offset, k=0.36, seconds=700):
  """A winding road on a rack that needs torque = (a / (1 + k|a|) - roll * g - offset) / laf + friction, through the real handle_log."""
  t = np.arange(0, seconds, 0.05)
  v = 25. + 5. * np.sin(t / 90.)
  accel = 0.35 * np.sin(2 * np.pi * t / 37. + 1.) + 0.3 * np.sin(2 * np.pi * t / 23.) + 0.25 * np.sin(2 * np.pi * t / 11. + 4.)
  roll = 0.02 * np.sin(t / 50.)
  torque = (accel / (1. + k * np.abs(accel)) - np.sin(roll) * 9.81 - offset) / laf + friction * np.tanh(np.gradient(accel, 0.05) / 0.03)
  pose = log.LivePose.new_message()
  for i in range(len(t)):
    estimator.handle_log(t[i], "carControl", NS(latActive=True))
    estimator.handle_log(t[i], "carOutput", NS(actuatorsOutput=NS(torque=-torque[i])))
    estimator.handle_log(t[i], "carState", NS(vEgo=v[i], steeringPressed=False))
    pose.orientationNED.x = float(roll[i])
    pose.angularVelocityDevice.z = float(accel[i] / v[i])
    estimator.handle_log(t[i], "livePose", pose)
  return estimator.get_msg().liveTorqueParameters


@pytest.mark.parametrize("laf, friction, offset", [(5.5, 0., 0.), (4.6, 0., 0.08), (6.3, 0., -0.08)])
def test_recovers_the_curve(laf, friction, offset):
  learned = drive(torqued.TorqueEstimator(car_params()), laf, friction, offset)
  assert learned.liveValid and learned.useParams and learned.calPerc == 100
  assert learned.latAccelFactorRaw == pytest.approx(laf, rel=0.01)
  assert learned.latAccelOffsetRaw == pytest.approx(offset, abs=0.01)
  assert learned.frictionCoefficientRaw < 0.003


@pytest.mark.parametrize("laf, friction, offset", [(5.0, 0.045, 0.05), (5.5, 0.05, 0.), (6.0, 0.04, -0.05)])
def test_recovers_the_curve_through_friction(laf, friction, offset):
  """As much friction as the real rack has. FRICTION_FACTOR of torqued covers its spread, so it learns a bit more than was put in."""
  learned = drive(torqued.TorqueEstimator(car_params()), laf, friction, offset)
  assert learned.liveValid
  assert learned.latAccelFactorRaw == pytest.approx(laf, rel=0.1)
  assert learned.latAccelOffsetRaw == pytest.approx(offset, abs=0.04)
  assert friction < learned.frictionCoefficientRaw < 1.5 * friction


def test_straight_line_does_not_fit_the_bent_rack():
  """What torqued did before: without the curve the slope is wrong, and the misfit passes for friction."""
  estimator = torqued.TorqueEstimator(car_params())
  estimator.linear_lateral_accel = CarInterfaceBase.get_linear_lateral_accel_default
  learned = drive(estimator, 5.5, 0., 0.)
  assert learned.latAccelFactorRaw > 5.5 * 1.1 and learned.frictionCoefficientRaw > 0.003


def test_buckets_cover_the_stock_3_nm():
  """1 m/s^2 takes a fifth of 10 Nm: with the stock bounds the outer buckets stay empty and nothing is ever learned."""
  estimator = torqued.TorqueEstimator(car_params())
  assert estimator.steer_range == pytest.approx(0.3)
  assert np.allclose(list(estimator.filtered_points.buckets), np.array(torqued.STEER_BUCKET_BOUNDS) * 0.3)
  estimator.steer_range = 1.0
  estimator.reset()
  learned = drive(estimator, 5.5, 0.05, 0.)
  assert not learned.liveValid and learned.latAccelFactorFiltered == 5.5


def test_bad_values_stay_within_the_stock_bounds():
  """A rack far from the description: latAccelFactor goes no further than 30 % of the car's value, friction 50 %, as on any other car."""
  estimator = torqued.TorqueEstimator(car_params())
  assert (estimator.min_lataccel_factor, estimator.max_lataccel_factor) == pytest.approx((3.85, 7.15))
  assert (estimator.min_friction, estimator.max_friction) == pytest.approx((0.025, 0.075))
  assert drive(estimator, 2.5, 0.03, 0.).liveValid
  for _ in range(6000):
    learned = estimator.get_msg().liveTorqueParameters
  assert learned.latAccelFactorRaw < 3. and 3.85 <= learned.latAccelFactorFiltered < 4.2


def test_other_cars_learn_a_straight_line_as_before():
  for platform, interface in interfaces.items():
    if platform == CADDY:
      continue
    cp = car.CarParams.new_message(carFingerprint=str(platform)).as_reader()
    assert interface.get_linear_lateral_accel_function(cp)(1.7, 20.) == 1.7 and interface.get_live_torque_steer_range(cp) == 1.0, platform
  assert list(torqued.TorqueEstimator(car_params(MAXI)).filtered_points.buckets) == torqued.STEER_BUCKET_BOUNDS
  assert list(torqued.TorqueEstimator(car.CarParams()).filtered_points.buckets) == torqued.STEER_BUCKET_BOUNDS


@pytest.mark.parametrize("version, restored", [(1, False), (torqued.VERSION, True)])
def test_values_of_the_straight_line_are_dropped(version, restored):
  """Parameters cached before the curve mean something else: they are not used, no manual reset needed."""
  estimator = torqued.TorqueEstimator(car_params())
  drive(estimator, 6.5, 0., 0.)
  msg = estimator.get_msg(with_points=True)
  msg.liveTorqueParameters.latAccelFactorFiltered = 6.5
  msg.liveTorqueParameters.version = version
  PARAMS.update(LiveTorqueParameters=msg.to_bytes(), CarParamsPrevRoute=car_params().as_builder().to_bytes())
  fresh = torqued.TorqueEstimator(car_params())
  assert fresh.filtered_params["latAccelFactor"].x == (6.5 if restored else 5.5)
  assert (len(fresh.filtered_points) > 0) == restored


@pytest.mark.parametrize("toggles, used", [
  ({}, True),
  ({"EnforceTorqueControl": True}, False),
  ({"EnforceTorqueControl": True, "LiveTorqueParamsToggle": True}, True),
  ({"EnforceTorqueControl": True, "LiveTorqueParamsToggle": True, "TorqueParamsOverrideEnabled": True}, False),
])
def test_switches(toggles, used):
  PARAMS.update(toggles)
  estimator = torqued.TorqueEstimator(car_params())
  torqued_ext.TorqueEstimatorExt.update_use_params(estimator)
  assert estimator.get_msg().liveTorqueParameters.useParams == used
