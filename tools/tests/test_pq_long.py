"""openpilot longitudinal on the Caddy (PQ35): own ACC frames, the radar's emergency braking and faults respected."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "opendbc_repo"))

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.volkswagen.interface import CarInterface

CAR = "VOLKSWAGEN_CADDY_10_20"
ACC_SYSTEM = 0x368


def make(alpha_long):
  fingerprint = {0: {0x440: 8}, 1: {0x1A0: 8}, 2: {}}
  CP = CarInterface.get_params(CAR, fingerprint, [], alpha_long, False, False)
  return CarInterface(CP, CarInterface.get_params_sp(CP, CAR, fingerprint, [], alpha_long, False, False))


class Car:
  def __init__(self, alpha_long=True):
    self.CI, self.packer, self.t = make(alpha_long), CANPacker("vw_pq"), 1_000_000_000
    for _ in range(12):   # the parser knows a frame only after it was first asked for, the speed is 0 until then: a drive-off
      self.step(active=False)

  def step(self, awv=None, adr=2, gra=0, accel=1.0, active=True, state="pid", kph=20., hold=0, engine=None):
    frames = [self.packer.make_can_msg("AWV", 2, awv or {}), self.packer.make_can_msg("ACC_System", 2, {"ACS_Sta_ADR": adr}),
              self.packer.make_can_msg("Motor_2", 0, {"MO2_Sta_GRA": gra}),
              self.packer.make_can_msg("Bremse_1", 0, {"BR1_Rad_kmh": kph}),
              self.packer.make_can_msg("Bremse_5", 0, {"ESP_Autohold_active": hold, "BR5_Stillstand": kph == 0.})]
    if engine is not None:
      frames.append(self.packer.make_can_msg("Motor_Bremse", 1, {"MOB_Freigabe": engine}))
    sent = None
    for _ in range(4):
      self.t += 10_000_000
      out = self.CI.update([(self.t, [(a, bytes(d), b) for a, d, b in frames])])
      CS = out[0] if isinstance(out, tuple) else out
      CC = structs.CarControl()
      CC.enabled = CC.longActive = active
      CC.actuators.accel, CC.actuators.longControlState = accel, state
      for address, dat, bus in self.CI.apply(CC.as_reader(), structs.CarControlSP(), self.t)[1]:
        if address == ACC_SYSTEM:
          assert bus == 0
          sent = int.from_bytes(bytes(dat), "little")
    return CS, None if sent is None else round(((sent >> 24) & 0x7FF) * 0.005 - 7.22, 3), sent


def test_off_by_default_and_tuned_as_the_stock_radar():
  stock, own = make(False).CP, make(True).CP
  assert not stock.openpilotLongitudinalControl and stock.pcmCruise and stock.safetyConfigs[0].safetyParam == 0
  assert stock.stopAccel == pytest.approx(-0.55)
  assert own.openpilotLongitudinalControl and not own.pcmCruise and own.safetyConfigs[0].safetyParam == 1
  assert own.stopAccel == pytest.approx(-2.0) and own.longitudinalActuatorDelay == pytest.approx(0.4)


def test_stock_mode_sends_no_acc_frame():
  assert Car(alpha_long=False).step()[2] is None


@pytest.mark.parametrize(("asked", "sent"), [(1.0, 1.0), (-2.0, -2.0), (5.0, 2.0), (-6.0, -3.5)])
def test_acceleration_and_limits(asked, sent):
  assert Car().step(accel=asked)[1] == pytest.approx(sent, abs=0.003)


def test_not_active_releases_the_request():
  _, accel, raw = Car().step(active=False)
  assert accel == pytest.approx(3.01) and not raw >> 23 & 1


@pytest.mark.parametrize("bit", ["ANB_Teilbremsung_Freigabe", "ANB_Zielbremsung_Freigabe"])
def test_never_accelerates_against_emergency_braking(bit):
  car = Car()
  assert car.step(accel=1.5)[1] == pytest.approx(1.5, abs=0.003)
  CS, accel, _ = car.step(awv={bit: 1}, accel=1.5)
  assert CS.stockAeb and accel == pytest.approx(0.0, abs=0.003)
  assert car.step(awv={bit: 1}, accel=-3.0)[1] == pytest.approx(-3.0, abs=0.003)


@pytest.mark.parametrize(("adr", "gra", "fault"), [(1, 1, False), (2, 0, False), (3, 0, True), (1, 3, True)])
def test_radar_or_engine_fault_is_a_cruise_fault(adr, gra, fault):
  assert Car().step(adr=adr, gra=gra)[0].accFaulted is fault


def test_drives_off_gently_until_the_hold_is_gone():
  car = Car()
  car.step(accel=-2.0, state="stopping", kph=0., hold=1)
  sent = [car.step(accel=1.2, kph=0., hold=i % 2)[1] for i in range(10)] + [car.step(accel=1.2, kph=2., hold=1)[1] for _ in range(30)]
  assert sent == pytest.approx([0.2] * 40, abs=0.003)
  assert [car.step(accel=1.2, kph=4.)[1] for _ in range(50)][-1] == pytest.approx(1.2, abs=0.003)


def test_a_car_that_does_not_move_asks_for_the_hold_again():
  car = Car()
  car.CI.CS.acc_type = 1
  real = car.packer.make_can_msg
  car.packer.make_can_msg = lambda n, b, v: real(n, b, {**v, "ACS_Typ_ACC": 1} if n == "ACC_System" else v)
  car.step(accel=-2.0, state="stopping", kph=0., hold=1)
  sent = [car.step(accel=1.2, kph=0., hold=0) for _ in range(100)]
  wish = [raw >> 38 & 1 for _, _, raw in sent]
  assert wish[0] == 0 and wish[-1] == 1 and 22 <= wish.index(1) <= 26     # 0.9 s, the module faults after 1.4
  assert sent[-1][1] == pytest.approx(-2.0, abs=0.003)


def test_the_engine_braking_bit_comes_from_the_powertrain_can():
  car = Car()
  assert car.CI.CS.pq_engine_brakes                              # no such frame at all: the careful side
  before = car.step()[0]
  for engine in (1, 0, 1, 0):
    CS = car.step(engine=engine)[0]
    assert car.CI.CS.pq_engine_brakes is bool(engine) and (CS.canValid, CS.canTimeout) == (before.canValid, before.canTimeout)
  frame = car.packer.make_can_msg("Motor_Bremse", 0, {"MOB_Freigabe": 1})
  car.CI.update([(car.t, [(frame[0], bytes(frame[1]), frame[2])])])
  assert not car.CI.CS.pq_engine_brakes                          # not from bus 0
  states = [(car.step()[0], car.CI.CS.pq_engine_brakes) for _ in range(50)]   # 2 s without the frame
  assert not states[0][1] and all(brakes for _, brakes in states[3:])
  assert all((CS.canValid, CS.canTimeout) == (before.canValid, before.canTimeout) for CS, _ in states)
  alt = car.CI.can_parsers["alt"]
  assert alt.can_valid and not alt.bus_timeout


def test_the_engine_braking_bit_reaches_the_request():
  car, seen = Car(), []
  update = car.CI.CC.pq_acc_request.update
  car.CI.CC.pq_acc_request.update = lambda *a: seen.append(a[-1]) or update(*a)
  car.step(engine=1)
  car.step(engine=0)
  assert seen[0] is True and seen[-1] is False


def test_stop_request():
  assert Car().step(accel=-2.0, state="stopping")[2] >> 38 & 1 == 0   # the radar did not report FollowToStop
  car = Car()
  car.CI.CS.acc_type = 1
  real = car.packer.make_can_msg
  car.packer.make_can_msg = lambda n, b, v: real(n, b, {**v, "ACS_Typ_ACC": 1} if n == "ACC_System" else v)
  assert car.step(accel=-2.0, state="stopping")[2] >> 38 & 1 == 1


@pytest.mark.parametrize(("accel", "kph", "sent"), [(-1., 0, -1.), (-2., 0, -2.), (-1., 30, -1.), (-1., 40, -1.1), (-1., 90, -1.2),
                                                    (-3.4, 90, -3.5), (1., 90, 1.), (0., 90, 0.)])
def test_braking_makes_up_for_the_weak_response_above_40(accel, kph, sent):
  from opendbc.sunnypilot.car.volkswagen.pq_brake_response import compensate_brake
  assert max(compensate_brake(accel, kph / 3.6), -3.5) == pytest.approx(sent)


def test_brake_compensation_reaches_the_acc_frame(monkeypatch):
  import opendbc.car.volkswagen.carcontroller as controller
  monkeypatch.setattr(controller, "compensate_brake", lambda accel, v: accel * 1.2)
  assert Car().step(accel=-1.0)[1] == pytest.approx(-1.2, abs=0.003)


def load(path, name, namespace):
  """One function out of a module that needs the device to import."""
  import ast
  source = (ROOT / path).read_text(encoding="utf-8")
  nodes = [n for n in ast.parse(source).body if getattr(n, "name", None) == name or
           (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) == "LONGITUDINAL_SERVICES")]
  exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), namespace)
  return namespace[name]


def test_dead_planner_radar_or_model_disables_our_longitudinal():
  from types import SimpleNamespace as NS
  lost = load("selfdrive/selfdrived/selfdrived.py", "longitudinal_inputs_lost", {})
  alive = dict.fromkeys(("longitudinalPlan", "radarState", "modelV2", "carControl", "alertDebug"), True)
  sm = NS(all_alive=lambda services: all(alive[s] for s in services))
  own, stock = NS(openpilotLongitudinalControl=True), NS(openpilotLongitudinalControl=False)
  assert not lost(own, sm)
  alive["alertDebug"] = False   # a service nobody needs for driving
  assert not lost(own, sm)
  for service in ("longitudinalPlan", "radarState", "modelV2", "carControl"):
    alive[service] = False
    assert lost(own, sm) and not lost(stock, sm)
    alive[service] = True


def test_following_distance_as_in_openpilot_1_0():
  from types import SimpleNamespace as NS
  names = NS(relaxed=2, standard=1, aggressive=0)
  follow = load("selfdrive/controls/lib/longitudinal_mpc_lib/long_mpc.py", "get_T_FOLLOW", {"log": NS(LongitudinalPersonality=names)})
  assert [follow(p) for p in (0, 1, 2)] == [1.25, 1.45, 1.45]


@pytest.mark.parametrize(("step", "level"), [(0, 1), (2, 1), (5, 3), (15, 5)])
def test_radar_gap_and_its_distance_setting_are_read_in_standby(step, level):
  car = Car()
  frame = car.packer.make_can_msg("ACC_GRA_Anzeige", 2, {"ACA_StaACC": 2, "ACA_gemZeitl": step, "ACA_Zeitluecke": level})
  for _ in range(2):
    car.t += 10_000_000
    _, CS_SP = car.CI.update([(car.t, [(frame[0], bytes(frame[1]), frame[2])])])
  assert (CS_SP.radarGapStep, CS_SP.radarGapLevel) == (step, level)


@pytest.mark.parametrize(("alpha_long", "enabled", "param"), [(True, True, 3), (True, False, 1), (False, True, 0)])
def test_active_radar_only_on_request_and_with_openpilot_longitudinal(alpha_long, enabled, param):
  from types import SimpleNamespace as NS
  from opendbc.car.volkswagen.values import VolkswagenFlags, VolkswagenSafetyFlags
  setup = load("sunnypilot/selfdrive/car/interfaces.py", "_initialize_active_radar",
               {"structs": structs, "VolkswagenFlags": VolkswagenFlags, "VolkswagenSafetyFlags": VolkswagenSafetyFlags,
                "cloudlog": NS(warning=lambda *_: None)})
  CP = make(alpha_long).CP
  setup(CP, enabled)
  assert CP.safetyConfigs[-1].safetyParam == param


def test_radar_running_its_own_acc_changes_nothing_for_the_car():
  car = Car()
  CS, accel, _ = car.step(adr=1, gra=1, accel=0.7)
  assert not CS.accFaulted and accel == pytest.approx(0.7, abs=0.003)
