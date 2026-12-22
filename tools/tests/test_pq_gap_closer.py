import importlib.util
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load():
  names = ("openpilot", "openpilot.common", "openpilot.common.realtime")
  saved = {name: sys.modules.get(name) for name in names}
  sys.modules.update({name: NS(DT_MDL=0.05) for name in names})
  try:
    spec = importlib.util.spec_from_file_location("pq_gap_closer", ROOT / "sunnypilot/selfdrive/controls/lib/gap_closer.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
  finally:
    for name, old in saved.items():
      if old is None:
        del sys.modules[name]
      else:
        sys.modules[name] = old
  return module


gap_closer = load()
GapCloser, MIN_VISION_GAP = gap_closer.GapCloser, gap_closer.MIN_VISION_GAP

DT = 0.05
STEP_LIMITS = [1.5, 4.0, 6.7, 8.2, 9.9, 11.5]  # m, from the 22.12.2026 drive


def radar_step(gap):
  return next((i + 1 for i, limit in enumerate(STEP_LIMITS) if gap < limit), 7)


def cs(v=0.0, **kw):
  return NS(**{**dict(vEgo=v, standstill=v == 0, gasPressed=False, brakePressed=False, stockAeb=False, stockFcw=False), **kw})


def lead(gap, v=0.0, prob=0.99, status=True):
  return NS(status=status, dRel=gap, vLead=v, modelProb=prob)


def drive(gap, *, vision=lambda gap: gap, step=radar_step, idle_push=0.0, seconds=40., events=None):
  """The car follows a request 0.4 s late, starts to move 1 s after it, and may creep by itself."""
  closer, v, gone, queue, held, trace = GapCloser(DT), 0.0, 0.0, deque([-2.0] * 8), 0.0, []
  for i in range(int(seconds / DT)):
    t = i * DT
    real = gap - gone
    CS, target, radar = cs(v), lead(vision(real)), step(real)
    if events:
      CS, target, radar = events(t, real, CS, target, radar)
    a = closer.update(True, CS, target, radar)
    queue.append(-2.0 if a is None else a)
    request = queue.popleft()
    held = held + DT if request > 0 else 0.0
    if v > 0 or held > 0.6:
      v = max(0.0, v + (request + (idle_push if request > -1.5 else 0.0)) * DT)
    gone += v * DT
    trace.append((t, gap - gone, v, a))
  return trace


@pytest.mark.parametrize("gap", [5.0, 6.0, 7.5, 9.0, 10.5])
@pytest.mark.parametrize("idle_push", [0.0, 0.3])
@pytest.mark.parametrize("vision", [lambda g: g, lambda g: min(g, 4.2), lambda g: g + 1.0])
def test_pulls_up_and_stops_close(gap, idle_push, vision):
  trace = drive(gap, vision=vision, idle_push=idle_push)
  assert 2.5 < trace[-1][1] < 4.0 and trace[-1][2] == 0
  assert max(row[2] for row in trace) < 1.5
  assert trace[-1][3] is None  # the usual hold is back


def test_goes_on_at_creep_speed_without_stopping_first():
  closer, outputs = GapCloser(DT), []
  for i in range(20):
    outputs.append(closer.update(True, cs(1.0), lead(7.0 - i * 0.05), 5))
  assert outputs[0] is None and outputs[-1] is not None and closer.creeping
  for v, gap, step in ((1.5, 7.0, 5), (1.0, 7.0, 2), (1.0, 2.8, 5), (1.0, 7.0, 0)):  # faster, near by radar, near by camera, no radar target
    closer = GapCloser(DT)
    assert all(closer.update(True, cs(v), lead(gap), step) is None for _ in range(20))


def test_stays_when_already_close_or_blind():
  for gap, kw in ((3.5, {}), (8.0, dict(step=lambda g: 0)), (8.0, dict(vision=lambda g: 2.5))):
    assert all(row[3] is None for row in drive(gap, **kw))
  assert all(row[3] is None for row in drive(8.0, events=lambda t, g, c, l, r: (c, lead(g, prob=0.5), r)))
  assert all(row[3] is None for row in drive(8.0, events=lambda t, g, c, l, r: (c, lead(g, status=False), r)))


def test_never_comes_nearer_than_the_camera_limit():
  trace = drive(9.0, step=lambda g: 5)
  assert trace[-1][1] > MIN_VISION_GAP - 0.8 and trace[-1][2] == 0


@pytest.mark.parametrize("change", ["target_lost", "cut_in_vision", "cut_in_radar"])
def test_stops_at_once_when_the_picture_changes(change):
  def events(t, gap, CS, target, radar):
    if t > 4.0:
      if change == "target_lost":
        target = lead(0.0, status=False)
      elif change == "cut_in_vision":
        target = lead(gap - 2.0)
      else:
        radar = 2
    return CS, target, radar
  trace = drive(10.5, events=events)
  start = next(row for row in trace if row[0] > 4.0)
  assert start[2] > 0.3
  stopped = next(row for row in trace if row[0] > 4.0 and row[2] == 0)
  assert stopped[0] - 4.0 < 2.2 and start[1] - stopped[1] < 1.2


@pytest.mark.parametrize("field", ["gasPressed", "brakePressed", "stockAeb", "stockFcw"])
def test_driver_and_radar_braking_win(field):
  closer = GapCloser(DT)
  for _ in range(40):
    out = closer.update(True, cs(), lead(8.0), 5)
  assert out > 0
  assert closer.update(True, cs(0.5, **{field: True}), lead(8.0), 5) is None and not closer.creeping
  assert GapCloser(DT).update(False, cs(), lead(8.0), 5) is None


def test_the_usual_plan_follows_a_car_that_drives_off():
  closer = GapCloser(DT)
  for _ in range(40):
    closer.update(True, cs(), lead(8.0), 5)
  assert closer.update(True, cs(0.5), lead(8.5, v=1.0), 5) is None and not closer.creeping


def test_gives_up_when_the_car_does_not_move():
  closer = GapCloser(DT)
  outputs = [closer.update(True, cs(), lead(8.0), 5) for _ in range(int(5.2 / DT))]
  assert max(o for o in outputs if o is not None) <= 1.1 and outputs[-1] is None
  assert all(closer.update(True, cs(), lead(8.0), 5) is None for _ in range(200))
  assert any(closer.update(True, cs(), lead(8.0), 6) for _ in range(40))  # the gap changed: another try
