import importlib.util
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "opendbc_repo"))

from opendbc.sunnypilot.car.volkswagen.pq_acc_request import PQAccRequest

DT = 0.05
LIB = "openpilot.sunnypilot.selfdrive.controls.lib"


def load():
  names = ("openpilot", "openpilot.common", "openpilot.common.realtime", "openpilot.sunnypilot", "openpilot.sunnypilot.selfdrive",
           "openpilot.sunnypilot.selfdrive.controls", LIB, f"{LIB}.radar_gap", f"{LIB}.stop_behind", f"{LIB}.lead_launch")
  saved = {name: sys.modules.get(name) for name in names}
  sys.modules.update({name: NS(DT_MDL=DT) for name in names})
  modules = []
  try:
    for name in ("radar_gap", "stop_behind", "lead_launch"):
      spec = importlib.util.spec_from_file_location(f"{LIB}.{name}", ROOT / f"sunnypilot/selfdrive/controls/lib/{name}.py")
      module = importlib.util.module_from_spec(spec)
      sys.modules[f"{LIB}.{name}"] = module
      spec.loader.exec_module(module)
      modules.append(module)
  finally:
    for name, old in saved.items():
      if old is None:
        del sys.modules[name]
      else:
        sys.modules[name] = old
  return modules


radar_gap, stop_behind, lead_launch = load()
RadarGap, StopBehind, LeadLaunch = radar_gap.RadarGap, stop_behind.StopBehind, lead_launch.LeadLaunch
MORE = stop_behind.RADAR_MORE


class Radar:
  """The gap steps as the firmware makes them, 25 times a second"""
  def __init__(self, level):
    self.level, self.f = level, None

  def step(self, gap, v):
    fit = 1 + int((gap >= radar_gap.step_limits(v, self.level)).sum())
    self.f = float(fit) if self.f is None else self.f + (fit - self.f) * DT / np.interp(v, (8, 15), (1.5, 0.5))
    return int(self.f + 0.5)


def cs(v=0.0, a=0.0, **kw):
  return NS(**{**dict(vEgo=v, aEgo=a, standstill=v < 0.02, gasPressed=False, brakePressed=False, stockAeb=False, stockFcw=False), **kw})


def lead(gap, v=0.0, a=0.0, prob=0.99, status=True):
  return NS(status=status, dRel=gap, vLead=v, aLeadK=a, modelProb=prob)


def usual_stop(v, left):
  """What the model asks for behind a standing car (22.12.2026): it stops early, softer and softer"""
  return max(-v * v / (2 * max(left, 0.1)), -0.35 - 0.65 * v) if v > 0.02 else 0.0


def follow(v, v_lead, gap):
  if v_lead > v - 0.3 and gap > 3 + v:
    return min(1.0, 0.6 * (v_lead - v) + 0.2 * (gap - 3 - v))
  return max(-v * v / (2 * max(gap - 5 + v_lead ** 2 / 2.4, 0.1)), -3.5)


def drive(gap, v=0.0, *, level=1, less=0.8, bite=1.0, push=0.0, lead_speed=lambda t: 0.0, seconds=30., model_gap=5.0, model=None,
          radar=None, events=None, old=False):
  """The car ahead starts `gap` m away, the radar shows RADAR_MORE more and the camera `less` m less than the radar, but not below 0.8.

  bite: how much more the brakes give than asked, push: idle"""
  stop, launch, request, source = StopBehind(DT), LeadLaunch(DT), PQAccRequest(DT / 5), Radar(level)
  a, ahead, x, trace, delayed, held, hold, last = 0.0, gap, 0.0, [], deque([0.0] * 4), 0.0, v == 0, 0.0
  v_seen = a_seen = 0.0
  for i in range(int(seconds / DT)):
    t = i * DT
    v_lead = lead_speed(t)
    ahead += v_lead * DT
    real = ahead - x
    a_seen = (v_lead - v_seen) / 0.3
    v_seen += a_seen * DT
    CS, target = cs(v, a), lead(max(real + MORE - less, min(real, 0.8)), v_seen, a_seen)
    step = source.step(real + MORE, v) if radar is None else radar(t, real)
    if events:
      CS, target, step = events(t, real, CS, target, step)
    e2e = follow(v, v_lead, real) if v_lead > 0.3 else usual_stop(v, real - model_gap)
    if model is not None:
      e2e = min(e2e, model(t, real, v))
    plan = min(e2e, usual_stop(v, target.dRel - 4.8) if v_lead <= 0.3 else 1.0)
    out = None if old else stop.update(True, CS, target, step, level, plan, e2e)
    go = launch.update(out is None and e2e > 0, CS, target, plan, e2e) if not old else None
    should_stop = stop.should_stop if out is not None else go is None and v < 0.3 and plan < 0.1
    want = out if out is not None else go if go is not None else plan
    last = last if should_stop and last <= -2.0 else max(min(last, 0.0) - 0.8 * DT, -2.0) if should_stop else want
    for _ in range(5):
      sent, _, _ = request.update(last, should_stop, v < 0.02, hold)
    delayed.append(sent)
    asked = delayed.popleft()
    held = held + DT if asked > 0 else 0.0
    if v < 0.02 and held < 0.6:
      v, a, hold = 0.0, 0.0, True
    else:
      hold = False
      pull = (asked * bite if asked < 0 else asked) + (push if asked > -1.5 else 0.0)
      a += (pull - a) * DT / 0.2
      v = max(v + a * DT, 0.0)
      if v == 0:
        a = 0.0
    x += v * DT
    trace.append(NS(t=t, gap=ahead - x, v=v, a=a, want=want, ours=out is not None, stop=should_stop, mean=stop.gap.mean, low=stop.gap.low))
  return trace


def stops(trace):
  return sum(1 for a, b in zip(trace, trace[1:], strict=False) if a.v > 0 and b.v == 0)


def test_limits_are_those_of_the_firmware():
  assert radar_gap.step_limits(0, 1) == pytest.approx([2.20, 4.20, 5.52, 6.84, 8.15, 9.47, 10.79, 12.10, 13.42, 14.73, 16.05, 17.37, 18.68, 20.0], abs=0.02)
  assert radar_gap.step_limits(0, 2)[:6] == pytest.approx([1.0, 1.4, 1.8, 2.2, 4.2, 5.96], abs=0.02)
  assert radar_gap.step_limits(0, 4)[8:11] == pytest.approx([2.07, 2.20, 4.20], abs=0.02)
  for level in range(1, 6):
    assert radar_gap.step_limits(50 / 3.6, level) == pytest.approx(
      [12.8, 14.9, 16.0, 17.0, 19.8, 21.5, 23.3, 27.1, 29.2, 31.3, 37.5, 41.7, 45.8, 54.2], abs=0.1)
    assert all(np.all(np.diff(radar_gap.step_limits(v, level)) > 0) for v in (0, 3, 8, 20))
  assert len(radar_gap.step_limits(0, 0)) == len(radar_gap.step_limits(0, 15)) == 14


@pytest.mark.parametrize("level", [1, 2, 3, 4])
@pytest.mark.parametrize("less", [-0.4, 1.0, 3.0])
def test_the_travelled_way_gives_the_distance(level, less):
  gap, radar, real, v = RadarGap(DT), Radar(level), 20.0, 4.0
  while real > 3.5:
    v = max(v - 0.4 * DT, 0.8)
    real -= v * DT
    gap.update(v, lead(real - less), radar.step(real, v), level)
  assert gap.mean == pytest.approx(real, abs=0.35) and gap.low < real + 0.1 and gap.high - gap.low < 1.2


def test_a_single_wrong_step_changes_nothing_and_another_target_starts_anew():
  gap, radar = RadarGap(DT), Radar(1)
  for i in range(100):
    gap.update(1.0, lead(8.5 - i * DT), radar.step(8.5 - i * DT, 1.0), 1)
  mean = gap.mean
  assert gap.update(0.0, lead(3.5), 9, 1) and gap.mean == pytest.approx(mean, abs=0.1)
  for _ in range(30):
    gap.update(0.0, lead(10.0), 7, 1)
  assert 9.4 < gap.mean < 10.8
  assert [gap.update(0.0, lead(10.0), 0, 1) for _ in range(10)][-1] is False


@pytest.mark.parametrize(("gap", "v", "lead_speed"), [
  (15, 4.0, lambda t: 0.0), (30, 7.0, lambda t: 0.0), (10, 7.0, lambda t: max(7 - 1.2 * t, 0.0)), (9, 3.0, lambda t: max(2.5 - 0.5 * t, 0.0))])
@pytest.mark.parametrize("level", [1, 2])
@pytest.mark.parametrize("less", [0.0, 1.5, 3.0])
@pytest.mark.parametrize(("bite", "push"), [(1.0, 0.0), (1.35, 0.0), (1.0, 0.3)])
def test_one_level_stop_at_the_radar_distance(gap, v, lead_speed, level, less, bite, push):
  trace = drive(gap, v, level=level, less=less, bite=bite, push=push, lead_speed=lead_speed, seconds=20.)
  assert 1.0 < trace[-1].gap < 2.4 and trace[-1].v == 0 and stops(trace) == 1
  assert min(row.want for row in trace if row.ours) > -2.0
  end = trace[max(i for i, row in enumerate(trace) if row.v >= 0.5) + 1:]  # the last braking, not a slow roll before it
  end = [row.want for row in end if row.v > 0.05]
  assert max(end) - min(end) < 1.4


def test_the_usual_plan_stopped_farther_and_not_always_the_same():
  far = [drive(15, 4.0, less=less, old=True, seconds=15.)[-1].gap for less in (0.0, 1.5, 3.0)]
  assert min(far) > 4.4 and max(far) - min(far) > 1.5


def roll_once(way, start=6.0, speed=0.4):
  return lambda t: speed if start < t <= start + way / speed else 0.0


@pytest.mark.parametrize("way", [0.1, 0.3])
@pytest.mark.parametrize("speed", [0.4, 1.0])
def test_stands_when_the_car_ahead_rolls_a_little(way, speed):
  trace = drive(1.5, lead_speed=roll_once(way, speed=speed), seconds=20.)
  assert all(row.v == 0 for row in trace) and trace[-1].gap == pytest.approx(1.5 + way, abs=0.06)


@pytest.mark.parametrize("way", [1.2, 2.0, 4.0])
@pytest.mark.parametrize("speed", [0.4, 1.0])
@pytest.mark.parametrize("less", [0.0, 1.5])
@pytest.mark.parametrize("level", [1, 2])
def test_pulls_up_when_the_car_ahead_has_gone_well_over_a_metre(way, speed, less, level):
  trace = drive(8.0, 2.5, level=level, lead_speed=roll_once(way, start=14.0, speed=speed), less=less, seconds=45.)
  before, after = [row for row in trace if row.t < 14.0], [row for row in trace if row.t >= 14.0]
  assert before[-1].v == 0 and 1.0 < before[-1].gap < 2.4 and stops(before) == 1
  assert after[-1].v == 0 and 1.0 < after[-1].gap < 2.6 and stops(after) <= (2 if way > 1.2 else 1)  # a slow long roll: up to it, and once more
  assert max(row.v for row in after) < 2.0
  if way > 1.2:
    assert after[-1].gap < before[-1].gap + way - 0.8


@pytest.mark.parametrize("wander", [0.4, 0.8])
@pytest.mark.parametrize("level", [1, 2])
def test_stands_while_the_camera_distance_wanders(wander, level):
  """Both cars stand for a long time: 0.5 m is usual, 0.8 m the most in 47 stops of 18-22.12.2026"""
  def events(t, real, CS, target, step):
    target.dRel += wander * min(max(t - 14.0, 0.0) / 5, 1.0)
    return CS, target, step
  trace = drive(8.0, 2.5, level=level, events=events, seconds=30.)
  assert stops(trace) == 1 and 1.0 < trace[-1].gap < 2.4


def test_pulls_up_from_a_far_stop_without_stops_on_the_way():
  for gap in (5.5, 7.7, 10.5):
    trace = drive(gap)
    assert 1.0 < trace[-1].gap < 2.4 and trace[-1].v == 0 and stops(trace) == 1


def test_drives_off_with_the_car_ahead():
  trace = drive(1.5, lead_speed=lambda t: min(max(t - 3, 0.0), 10.0), seconds=10.)
  assert 3.5 < next(row.t for row in trace if row.v > 0.1) < 6.5 and trace[-1].v > 4 and min(row.gap for row in trace) > 1.3


@pytest.mark.parametrize("change", ["radar", "camera", "unsure", "elsewhere"])
def test_without_a_sure_distance_the_usual_plan_decides(change):
  def events(t, real, CS, target, step):
    if change == "radar":
      step = 0
    elif change == "camera":
      target.status = False
    elif change == "unsure":
      target.modelProb = 0.5
    else:
      target.dRel = real - 6.0
    return CS, target, step
  for gap in (12.0, 7.7):
    assert not any(row.ours for row in drive(gap, events=events, seconds=8.))


def test_a_harder_braking_model_wins():
  """A pedestrian between the cars while the car rolls up"""
  trace = drive(12, 3.0, model=lambda t, real, v: -2.3 if t > 2 and v > 0 else 0.0, seconds=6.)
  assert not any(row.ours for row in trace if 2.1 < row.t and row.v > 0.7) and trace[-1].gap > 5
  assert min(row.want for row in trace) < -1.7


def warm(gap=8.0, v=0.0, step=None):
  stop, radar = StopBehind(DT), Radar(1)
  for _ in range(60):
    out = stop.update(True, cs(v), lead(gap), step or radar.step(gap, v), 1, -0.1, -0.1)
  return stop, radar, out


@pytest.mark.parametrize("field", ["gasPressed", "brakePressed", "stockAeb", "stockFcw"])
def test_driver_and_radar_braking_win(field):
  stop, radar, out = warm()
  assert out > 0
  assert stop.update(True, cs(0.0, **{field: True}), lead(8.0), radar.step(8.0, 0), 1, -0.1, -0.1) is None
  assert StopBehind(DT).update(False, cs(), lead(8.0), 5, 1, -0.1, -0.1) is None


def test_not_above_its_speed_nor_with_something_new_in_front():
  stop, radar, out = warm()
  assert stop.update(True, cs(5.5), lead(8.0), radar.step(8.0, 0), 1, -0.1, -0.1) is None
  stop, radar, out = warm()
  assert out > 0 and stop.update(True, cs(), lead(5.0), radar.step(8.0, 0), 1, -0.1, -0.1) is None


def test_stands_near_by_whatever_the_plan_says():
  stop, radar = StopBehind(DT), Radar(1)
  for _ in range(60):
    out = stop.update(True, cs(), lead(3.0), radar.step(1.6, 0), 1, 0.6, 0.6)
  assert out == 0 and stop.should_stop


def test_gives_up_when_the_car_does_not_move():
  stop, radar, out = warm()
  outputs = [stop.update(True, cs(), lead(8.0), radar.step(8.0, 0), 1, -0.1, -0.1) for _ in range(300)]
  assert max(outputs) <= 0.5 and outputs[-1] <= 0 and stop.should_stop
  assert max(outputs[-150:]) <= 0
  assert max(stop.update(True, cs(), lead(9.5), radar.step(9.5, 0), 1, -0.1, -0.1) or 0 for _ in range(100)) > 0.3  # the gap changed: another try
