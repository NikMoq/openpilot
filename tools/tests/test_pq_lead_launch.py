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
  assert request.update(0.6, False, False) == (0.6, 0.2, 3.0)


def test_a_car_that_does_not_stop_gets_the_full_ramp():
  request = PQAccRequest(0.02)
  sent = [request.update(max(-0.5 - 0.8 * i * 0.02, -2.0), True, False)[0] for i in range(150)]
  assert sent[40] == -0.5 and sent[60] == pytest.approx(-1.46) and sent[-1] == -2.0


@pytest.mark.parametrize(("accel", "tolerance", "jerk"), [(-3.5, 0.0, 4.9), (-2.5, 0.0, 3.5), (-0.2, 0.0, 3.0), (0.0, 0.2, 3.0), (1.5, 0.2, 3.0)])
def test_tolerance_and_jerk(accel, tolerance, jerk):
  assert PQAccRequest(0.02).update(accel, False, False) == pytest.approx((accel, tolerance, jerk))
  assert PQAccRequest(0.02).update(-3.0, True, False)[0] == -3.0   # hard braking is never made weaker by the stop shape
