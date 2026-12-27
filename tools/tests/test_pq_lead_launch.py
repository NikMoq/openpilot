import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "opendbc_repo"))

from opendbc.sunnypilot.car.volkswagen import pq_acc_request
from opendbc.sunnypilot.car.volkswagen.pq_acc_request import PQAccRequest

DT = 0.05


def load():
  names = ("openpilot", "openpilot.common", "openpilot.common.realtime")
  saved = {name: sys.modules.get(name) for name in names}
  sys.modules.update({name: NS(DT_MDL=DT) for name in names})
  try:
    spec = importlib.util.spec_from_file_location("pq_lead_launch", ROOT / "sunnypilot/selfdrive/controls/lib/lead_launch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
  finally:
    for name, old in saved.items():
      if old is None:
        del sys.modules[name]
      else:
        sys.modules[name] = old
  return module


module = load()
AGGRESSIVE, STANDARD, RELAXED = module.Personality.aggressive, module.Personality.standard, module.Personality.relaxed


def cs(v=0.0, **kw):
  return NS(**{**dict(vEgo=v, gasPressed=False, brakePressed=False, stockAeb=False, stockFcw=False), **kw})


def lead(gap=3.5, v=1.5, a=0.5, prob=0.99, status=True):
  return NS(status=status, dRel=gap, vLead=v, aLeadK=a, modelProb=prob)


def run(CS=None, target=None, plan=0.2, limit=0.5, active=True, frames=40, **kw):
  launch = module.LeadLaunch(DT)
  return [launch.update(active, CS or cs(), target or lead(), plan, limit, **kw) for _ in range(frames)]


def test_goes_with_the_car_ahead():
  out = run()
  assert out[0] is None and out[-1] == pytest.approx(0.8 * 1.5 + 0.25 * 0.5)


@pytest.mark.parametrize(("personality", "max_accel", "jerk"), [(RELAXED, 1.2, 1.5), (STANDARD, 1.6, 2.0), (AGGRESSIVE, 2.0, 2.5)])
def test_the_driving_mode_sets_the_pace(personality, max_accel, jerk):
  given = [a for a in run(target=lead(gap=20., v=10.), plan=0.0, personality=personality) if a is not None]
  assert given[0] == pytest.approx(0.2) and max(given) == given[-1] == pytest.approx(max_accel)
  assert max(b - a for a, b in zip(given, given[1:], strict=False)) == pytest.approx(jerk * DT)


def test_keeps_the_distance_of_the_planner():
  near, far = (run(CS=cs(4.0), target=lead(gap=8.0, v=5.0), plan=-1.0, t_follow=t)[-1] for t in (1.25, 1.45))
  assert near - far == pytest.approx(0.25 * 4.0 * 0.2)


@pytest.mark.parametrize("kw", [
  dict(active=False), dict(limit=0.0), dict(limit=-0.5), dict(plan=2.0), dict(CS=cs(gasPressed=True)), dict(CS=cs(brakePressed=True)),
  dict(CS=cs(stockAeb=True)), dict(CS=cs(stockFcw=True)), dict(target=lead(status=False)), dict(target=lead(prob=0.5)),
  dict(target=lead(gap=1.5)), dict(target=lead(v=0.3)), dict(target=lead(a=-1.0)), dict(CS=cs(8.5), target=lead(gap=30., v=12.)),
  dict(CS=cs(3.0), target=lead(gap=4.0, v=3.0))])
def test_the_usual_plan_decides(kw):
  assert run(**kw) == [None] * 40


def test_braking_car_ahead_ends_it_at_once():
  launch = module.LeadLaunch(DT)
  for _ in range(20):
    out = launch.update(True, cs(), lead(), 0.0, 0.5)
  assert out > 0.5
  assert launch.update(True, cs(1.0), lead(v=1.5, a=-0.5), 0.0, 0.5) is None and not launch.on


def test_stop_request_as_the_stock_radar():
  request, sent = PQAccRequest(0.02), []
  for i in range(150):   # openpilot's ramp, the car stands after 0.4 s
    sent.append(request.update(max(-0.5 - 0.8 * i * 0.02, -2.0), True, i >= 20))
  assert all(row == (-0.5, 0.0, 3.0) for row in sent[:44])     # level until the hold
  assert sent[50] == (-2.0, 0.2, 4.0) and sent[-1] == (-2.0, 0.2, 4.0)
  assert request.update(-2.0, True, False)[0] == -2.0          # rolls on a slope: the hold stays
  assert request.update(0.6, False, False) == (0.2, 0.2, 1.8)   # the hold is only just gone


def drive_off(moves_at, hold_until, flicker=(), steps=150, accel=1.2):
  request = PQAccRequest(0.02)
  for _ in range(100):
    request.update(-2.0, True, True, True)
  return [request.update(accel, False, i < moves_at, i < hold_until or i in flicker) for i in range(steps)]


def test_drives_off_as_the_stock_radar():
  sent = drive_off(moves_at=30, hold_until=12)
  assert all(row == (0.2, 0.2, 1.8) for row in sent[:30])      # one level until the car rolls
  accel = [row[0] for row in sent]
  assert accel[33] > 0.2 and accel[-1] == 1.2 and max(b - a for a, b in zip(accel, accel[1:], strict=False)) < 0.04


def test_no_more_while_the_hold_is_not_gone_for_good():
  # 15:55:02, the hold flickers until the wheels turn; 18:33:36, it stays on in motion
  assert all(row[0] == 0.2 for row in drive_off(moves_at=36, hold_until=12, flicker=(14, 16, 18, 20, 30, 37))[:46])
  assert all(row[0] == 0.2 for row in drive_off(moves_at=36, hold_until=150))


def test_asks_for_more_when_the_hold_is_gone_and_the_car_stands():
  accel = [row[0] for row in drive_off(moves_at=400, hold_until=12, steps=54)]
  assert accel[30] == 0.2 and 0.9 < accel[-1] < 1.1 and max(b - a for a, b in zip(accel, accel[1:], strict=False)) == pytest.approx(0.036)


def test_braking_ends_the_drive_off_at_once():
  request = PQAccRequest(0.02)
  assert request.update(1.0, False, True, True)[0] == 0.2
  assert request.update(-0.7, False, False, False) == pytest.approx((-0.7, 0.0, 3.0))
  assert request.update(0.05, False, True, False)[0] == 0.05    # never more than asked for


@pytest.mark.parametrize("stopping", [False, True])
def test_no_more_request_after_a_short_braking_while_the_hold_goes(stopping):
  # the engine must not leave its ACC braking and come back to it before the hold is gone
  request = PQAccRequest(0.02)
  request.update(-2.0, True, True, True)
  assert request.update(1.0, False, True, True)[0] == 0.2
  assert [request.update(-0.7, stopping, False, False)[0] for _ in range(5)] == [-0.7] * 5
  assert [request.update(1.0, False, False, False)[0] for _ in range(12)] == [0.2] * 12
  assert [request.update(1.0, False, False, False)[0] for _ in range(40)][-1] == 1.0


def test_braking_after_the_hold_ends_the_drive_off():
  request = PQAccRequest(0.02)
  request.update(1.0, False, True, True)
  assert [request.update(-0.7, False, False, False)[0] for _ in range(25)] == [-0.7] * 25
  assert request.update(1.0, False, False, False) == (1.0, 0.2, 3.0)


def test_a_long_stand_without_a_wish_to_go_does_not_open_the_limit():
  request = PQAccRequest(0.02)
  for _ in range(500):
    request.update(-0.1, False, True, True)
  assert [request.update(1.0, False, True, True)[0] for _ in range(100)] == [0.2] * 100


def test_a_car_that_does_not_stop_gets_the_full_ramp():
  request = PQAccRequest(0.02)
  sent = [request.update(max(-0.5 - 0.8 * i * 0.02, -2.0), True, False)[0] for i in range(150)]
  assert sent[40] == -0.5 and sent[60] == pytest.approx(-1.46) and sent[-1] == -2.0


@pytest.mark.parametrize(("accel", "tolerance", "jerk"), [(-3.5, 0.0, 4.9), (-2.5, 0.0, 3.5), (-0.2, 0.0, 3.0), (0.0, 0.2, 3.0), (1.5, 0.2, 3.0)])
def test_tolerance_and_jerk(accel, tolerance, jerk):
  assert PQAccRequest(0.02).update(accel, False, False) == pytest.approx((accel, tolerance, jerk))
  assert PQAccRequest(0.02).update(-3.0, True, False)[0] == -3.0   # hard braking is never made weaker by the stop shape


class Module:
  """The hold of the brake module: comes with the wish to stand, goes with gas, counts the time at a standstill without it"""
  def __init__(self, delay=5, release=12, holds=True):
    self.delay, self.release, self.holds = delay, release, holds
    self.hold, self.count, self.worst, self.n = True, 0.0, 0.0, 0

  def step(self, wish, accel, standstill):
    self.n = self.n + 1 if wish != self.hold else 0
    if self.n > (self.delay if wish else self.release) and (accel > 0 or wish) and (self.holds or not wish):
      self.hold, self.n = wish, 0
    if standstill:
      self.count = max(self.count + (-0.02 if self.hold else 0.02), 0.0)
    self.worst = max(self.worst, self.count)


def stuck(accel=1.2, moves=lambda i, sent: False, steps=1000, module=None):
  """Drives off from the hold, returns the frames as (request, wish to stand, hold, rolls)"""
  request, brake, rows = PQAccRequest(0.02), module or Module(), []
  for _ in range(100):
    request.update(-2.0, True, True, True)
  sent = 0.0
  for i in range(steps):
    rolls = moves(i, sent)
    sent = request.update(accel(i) if callable(accel) else accel, False, not rolls, brake.hold)[0]
    rows.append((sent, request.hold_again, brake.hold, rolls))
    brake.step(request.hold_again, sent, not rolls)
  return rows, brake, request


def tries(rows):
  return [max(a for a, again, _, _ in part) for part in split(rows)]


def split(rows):
  parts, last = [], True
  for row in rows:
    if not row[1]:
      if last:
        parts.append([])
      parts[-1].append(row)
    last = row[1]
  return parts


@pytest.mark.parametrize("wait", [True, False])
def test_a_car_that_does_not_move_is_held_again_before_the_fault(monkeypatch, wait):
  monkeypatch.setattr(pq_acc_request, "WAIT_FOR_RELEASE", wait)
  rows, brake, _ = stuck()
  assert 0.9 <= brake.worst < 1.1                              # the module faults at 1.4
  gas = tries(stuck(accel=5.0)[0])
  assert len(gas) == 3 and gas[0] < gas[1] < gas[2]            # more gas each time
  assert all(row[1] and row[2] and row[0] == -2.0 for row in rows[-500:])  # then it stays in the hold
  assert max(a for a, *_ in rows) <= 1.2                       # never more than the plan asks for


def test_the_hold_lasts_until_the_count_of_the_module_is_back_at_zero():
  rows, _, _ = stuck()
  first = next(i for i, row in enumerate(rows) if row[1])
  again = next(i for i, row in enumerate(rows[first:]) if not row[1])
  assert 0.9 <= again * 0.02 <= 1.2 and rows[first][0] == -2.0 and rows[first + again][0] == pytest.approx(0.7)


def test_a_usual_start_is_not_disturbed():
  # 108 starts of the stock radar: the wheels turned up to 0.88 s after the end of the hold
  rows, _, request = stuck(moves=lambda i, _: i >= 13 + 44)
  assert not any(row[1] for row in rows) and rows[-1][0] == 1.2 and request.tries == 0


def test_moves_at_the_second_try():
  rows, _, request = stuck(moves=lambda i, sent, state=[False]: state.__setitem__(0, state[0] or sent > 1.15) or state[0], accel=1.5)
  assert len(split(rows)) == 2 and rows[-1][0] == 1.5 and request.tries == 0


def test_short_moves_in_a_jam_add_up_as_in_the_module():
  # eight starts with 0.3 s at a standstill and 0.2 s of rolling: the module does not forget while the car rolls
  brake = Module()
  rows, brake, _ = stuck(moves=lambda i, _: i % 25 >= 15, module=brake, steps=400)
  assert any(row[1] for row in rows) and brake.worst < 1.2


def test_the_hold_stays_when_the_plan_stops_too():
  request = PQAccRequest(0.02)
  while not request.hold_again:
    request.update(1.0, False, True, False)
  assert request.update(0.0, True, True, False) == (-2.0, 0.2, 4.0)
  assert request.tries == 0
  sent = [(request.update(0.0, True, True, True), request.hold_again) for _ in range(100)]
  assert all(row == (-2.0, 0.2, 4.0) for row, _ in sent)       # no jump when the usual stop takes over
  assert [again for _, again in sent] == sorted((again for _, again in sent), reverse=True) and not sent[-1][1]


def test_a_plan_that_keeps_changing_its_mind_waits_for_the_count():
  # 24.12.2026, emulator: 20 nudges in a row, the plan's own stop dropped the hold too early and the module's count ran away
  request, brake, sent = PQAccRequest(0.02), Module(delay=2, release=3), 0.0
  for i in range(2000):
    stopping = i % 12 >= 9
    sent = request.update(-0.3 if stopping else 1.2, stopping, True, brake.hold)[0]
    brake.step(stopping or request.hold_again, sent, True)
  assert brake.worst < 1.1


@pytest.mark.parametrize(("engine", "again"), [(True, True), (False, False)])
def test_the_count_ends_when_the_engine_stops_braking_in_motion(engine, again):
  request, asked = PQAccRequest(0.02), []
  for i in range(200):
    stands = i % 25 < 10
    request.update(1.0, False, stands, False, True, stands, engine or stands)
    asked.append(request.hold_again)
  assert any(asked) is again


@pytest.mark.parametrize("late", [1, 2, 4])
def test_a_short_break_of_the_engine_at_the_halt_keeps_the_count(late):
  # 24.12.2026, emulator: the module already stands and keeps its count, its standstill bit reaches openpilot some frames later
  request, count = PQAccRequest(0.02), 0.0
  for i in range(400):
    stands = i >= late and (i - late) % 25 < 10
    request.update(1.0, False, stands, False, True, stands, i % 25 >= 5)
    count += 0.02 if i % 25 < 10 else 0.0
    if request.hold_again:
      break
  assert request.hold_again and count < 1.2


def test_the_engine_does_not_end_the_count_at_a_standstill():
  request = PQAccRequest(0.02)
  assert any(request.update(1.0, False, True, False, True, True, False)[0] == -2.0 for _ in range(50))


def test_no_gas_and_no_wish_to_stand_ends_in_the_hold_too():
  request = PQAccRequest(0.02)
  sent = [request.update(-0.1, False, True, False) for _ in range(60)]
  assert sent[0][0] == -0.1 and sent[-1] == (-2.0, 0.2, 4.0) and request.hold_again


def test_the_driver_ends_it():
  rows, _, request = stuck()
  assert request.hold_again
  assert request.update(0.0, False, True, True, False)[0] == 0.0 and not request.hold_again and request.tries == 0


def test_counts_by_the_standstill_of_the_module():
  # the wheel speed stays at zero up to 2 s after the module saw the car move (21.12.2026, 19:03)
  request = PQAccRequest(0.02)
  request.update(-2.0, True, True, True, True, True)
  assert not any(request.update(0.2, False, True, False, True, i < 30)[0] < 0 for i in range(130))
  assert request.unheld == pytest.approx(0.6)


def test_without_the_wait_the_request_grows_at_once(monkeypatch):
  monkeypatch.setattr(pq_acc_request, "WAIT_FOR_RELEASE", False)
  accel = [row[0] for row in drive_off(moves_at=36, hold_until=30, flicker=(32, 34), accel=2.0, steps=60)]
  assert accel[0] == pytest.approx(0.2, abs=0.051) and accel[-1] == 2.0
  assert max(b - a for a, b in zip(accel, accel[1:], strict=False)) == pytest.approx(0.05)


def test_without_the_wait_a_hold_still_on_in_motion_changes_nothing(monkeypatch):
  monkeypatch.setattr(pq_acc_request, "WAIT_FOR_RELEASE", False)
  accel = [row[0] for row in drive_off(moves_at=10, hold_until=150, accel=1.6)]
  assert accel == sorted(accel) and accel[-1] == 1.6
