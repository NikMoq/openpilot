import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "opendbc_repo"))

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


def cs(v=0.0, **kw):
  return NS(**{**dict(vEgo=v, gasPressed=False, brakePressed=False, stockAeb=False, stockFcw=False), **kw})


def lead(gap=3.5, v=1.5, a=0.5, prob=0.99, status=True):
  return NS(status=status, dRel=gap, vLead=v, aLeadK=a, modelProb=prob)


def run(CS=None, target=None, plan=0.2, limit=0.5, active=True, frames=40):
  launch = module.LeadLaunch(DT)
  return [launch.update(active, CS or cs(), target or lead(), plan, limit) for _ in range(frames)]


def test_goes_with_the_car_ahead():
  out = run()
  assert out[0] is None and out[-1] == pytest.approx(0.6 * 1.5 + 0.25 * 0.5)
  given = [a for a in out if a is not None]
  assert all(b - a <= module.JERK * DT + 1e-9 for a, b in zip(given, given[1:], strict=False))
  assert max(a for a in run(target=lead(gap=20., v=10.)) if a is not None) == pytest.approx(module.MAX_ACCEL)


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
  sent = drive_off(moves_at=50, hold_until=12)
  assert all(row == (0.2, 0.2, 1.8) for row in sent[:50])      # one level until the car rolls
  accel = [row[0] for row in sent]
  assert accel[52] > 0.2 and accel[-1] == 1.2 and max(b - a for a, b in zip(accel, accel[1:], strict=False)) < 0.04


def test_no_more_while_the_hold_is_not_gone_for_good():
  # 15:55:02, the hold flickers until the wheels turn; 18:33:36, it stays on in motion
  assert all(row[0] == 0.2 for row in drive_off(moves_at=36, hold_until=12, flicker=(14, 16, 18, 20, 30, 37))[:46])
  assert all(row[0] == 0.2 for row in drive_off(moves_at=36, hold_until=150))


def test_uphill_start_asks_for_more_after_a_while():
  accel = [row[0] for row in drive_off(moves_at=400, hold_until=12, steps=300)]
  assert accel[155] == 0.2 and accel[-1] == 1.2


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
    request.update(-0.1, False, True, False)
  assert [request.update(1.0, False, True, False)[0] for _ in range(100)] == [0.2] * 100


def test_a_car_that_does_not_stop_gets_the_full_ramp():
  request = PQAccRequest(0.02)
  sent = [request.update(max(-0.5 - 0.8 * i * 0.02, -2.0), True, False)[0] for i in range(150)]
  assert sent[40] == -0.5 and sent[60] == pytest.approx(-1.46) and sent[-1] == -2.0


@pytest.mark.parametrize(("accel", "tolerance", "jerk"), [(-3.5, 0.0, 4.9), (-2.5, 0.0, 3.5), (-0.2, 0.0, 3.0), (0.0, 0.2, 3.0), (1.5, 0.2, 3.0)])
def test_tolerance_and_jerk(accel, tolerance, jerk):
  assert PQAccRequest(0.02).update(accel, False, False) == pytest.approx((accel, tolerance, jerk))
  assert PQAccRequest(0.02).update(-3.0, True, False)[0] == -3.0   # hard braking is never made weaker by the stop shape
