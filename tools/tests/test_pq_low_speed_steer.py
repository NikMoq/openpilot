"""Low-speed torque ceiling of the 10 Nm PQ rack: 22.12.2026 the released wheel was spun at 850 deg/s at 1-3 km/h."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "opendbc_repo"))

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.sunnypilot.car.volkswagen.pq_low_speed_steer import limit_low_speed_torque

KPH = 1 / 3.6
HCA = 0xD2


@pytest.mark.parametrize("sign", [1, -1])
def test_ceiling_by_speed(sign):
  for kph, ceiling in ((0, 250), (3, 250), (10, 400), (15, 700), (20, 1000), (120, 1000)):
    assert limit_low_speed_torque(sign * 1000, kph * KPH, 0.) == pytest.approx(sign * ceiling, abs=1)
  assert limit_low_speed_torque(sign * 200, 0., 0.) == sign * 200   # below the ceiling nothing changes
  assert limit_low_speed_torque(0, 0., 800.) == 0


@pytest.mark.parametrize("sign", [1, -1])
def test_torque_fades_only_while_the_wheel_already_turns_its_way(sign):
  assert limit_low_speed_torque(sign * 1000, 2 * KPH, sign * 200.) == sign * 250
  assert limit_low_speed_torque(sign * 1000, 2 * KPH, sign * 300.) == sign * 125
  assert limit_low_speed_torque(sign * 1000, 2 * KPH, sign * 400.) == 0
  assert limit_low_speed_torque(sign * 1000, 2 * KPH, sign * -800.) == sign * 250   # slows the wheel down
  assert limit_low_speed_torque(sign * 1000, 20 * KPH, sign * 800.) == sign * 1000


def test_no_steps_over_speed_and_rate():
  for rate in range(0, 1000, 50):
    line = [limit_low_speed_torque(1000, v / 20 * KPH, rate) for v in range(500)]
    assert all(0 <= b - a <= 14 for a, b in zip(line, line[1:], strict=False))


class Car:
  def __init__(self, kph):
    fingerprint = {0: {0x440: 8}, 1: {0x1A0: 8}, 2: {}}
    args = ("VOLKSWAGEN_CADDY_10_20", fingerprint, [], False, False, False)
    CP = CarInterface.get_params(*args)
    self.CI = CarInterface(CP, CarInterface.get_params_sp(CP, *args))
    self.packer, self.t, self.kph = CANPacker("vw_pq"), 1_000_000_000, kph

  def step(self, torque, rate):
    self.t += 10_000_000
    out = self.CI.update([(self.t, [])])
    CS = self.CI.CS.out
    CS.vEgo, CS.steeringRateDeg, CS.steeringTorque = self.kph * KPH, rate, 0.
    CC = structs.CarControl()
    CC.enabled = CC.latActive = True
    CC.actuators.torque = torque
    self.CI.apply(CC.as_reader(), structs.CarControlSP(), self.t)
    assert out is not None
    return self.CI.CC.apply_torque_last


def test_controller_uses_it():
  slow, fast = Car(2), Car(60)
  assert abs([slow.step(-1., 0.) for _ in range(500)][-1]) <= 250
  assert abs([fast.step(-1., 0.) for _ in range(500)][-1]) >= 990
  spun = [slow.step(-1., -500.) for _ in range(30)]
  assert spun[-1] == 0 and max(b - a for a, b in zip(spun, spun[1:], strict=False)) <= 33   # the usual release step
