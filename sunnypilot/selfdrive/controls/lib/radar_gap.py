"""Distance to a car that stands still, from the gap steps of the PQ35 radar and the travelled way.

The radar (7N0907572C) sends no distance, only a gap of 1-15 steps (ACA_gemZeitl). The limits of the steps come from its
firmware: they depend on the speed and on the distance setting, and the step is smoothed for 0.5-1.5 s. While the car
rolls up to a standing one it crosses several limits, and only one distance fits all of them: 30 approaches of
18-22.12.2026 gave the place of the stop within 0.2 m. The camera shows 0-3.5 m less there, a different amount each time.
These are metres of the radar scale: between the bumpers there is less, see RADAR_MORE in stop_behind.py.
"""
import numpy as np

from openpilot.common.realtime import DT_MDL

STEP_V = 3556 / 256                                       # m/s, the speed of the second set of limits (50 km/h)
STEP_T = np.array([2048, 2662, 3686, 4915, 7373]) / 2048  # s, the five distance settings
NEAR, MIDDLE, FAR = 282 / 128, 538 / 128, 20.0            # m at a standstill
SMOOTH_V, SMOOTH_T = (8.0, 15.0), (1.5, 0.5)

GRID = np.arange(0.6, 70.0, 0.1)  # m
STEP_LOSS = 0.1
CAMERA_LESS, CAMERA_MORE = 4.0, 1.5  # m the camera may show less or more than the radar
CAMERA_STD = 1.0
LEAD_STOPPED_V = 0.5   # m/s by the camera: noise of a standing car
STANDING_V = 0.05      # m/s
CAMERA_T = 1.0         # s, both cars stand: the median of the camera distance
CAMERA_NOISE = 0.5     # m it wanders by itself then (90% of 50 stops: 0.42); more: the car ahead has moved
MEMORY_T = 15.0        # s
MOVING_MEMORY_T = 0.5  # s while the car ahead moves: its speed is known by the camera only, and late
SETTLE_T = 1.0         # s the short memory goes on after it stopped
LOST_T = 0.3           # s without a target
JUMP, JUMP_T = 3, 0.2  # steps at once: another target, unless it was a single wrong frame
WRONG, WRONG_T = 0.25, 0.6  # the steps do not fit the distance: the car ahead has moved


def moving_limits():
  d = STEP_V * STEP_T
  limits = np.zeros(14)
  quarter = np.diff(d) / 4
  limits[1::3], limits[3::3] = np.append(d[:-1] + quarter, 0)[:len(limits[1::3])], d[1:] - quarter
  limits[2::3] = (limits[1:12:3] + limits[3::3]) / 2
  limits[0], limits[13] = 2 * d[0] - limits[1], 2 * d[4] - limits[12]
  return limits


def standing_limits(level):
  a, b = 3 * level - 3, 3 * level - 2
  near = np.linspace(1.0, NEAR, a + 1) if a else np.array([NEAR])
  return np.concatenate([near, np.linspace(MIDDLE, min(FAR, MIDDLE + 2.0 * (13 - b)), 14 - b)])


MOVING = moving_limits()
STANDING = {level: standing_limits(level) for level in range(1, 6)}


def step_limits(v, level):
  """Distances (m) where the radar goes over to the next step"""
  w = min(max(v / STEP_V, 0.0), 1.0)
  return STANDING[min(max(level, 1), 5)] * (1 - w) + MOVING * w


class RadarGap:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.reset()

  def reset(self, step=0):
    self.distance = GRID.copy()
    self.smooth = None  # a new target starts with its step, not smoothed
    self.score = np.zeros(len(GRID))
    self.step = step
    self.lost = self.wrong = self.jump = 0.0
    self.settle = SETTLE_T
    self.leave()
    self.mean = self.low = self.high = 0.0
    self.valid = False

  def leave(self):
    self.camera = []
    self.camera_start = None
    self.camera_moved = 0.0

  def _moved(self, lead):
    """How far the car ahead has moved since the last frame while this one stands: its speed is too small to go by"""
    if not lead.status:
      return 0.0
    self.camera = self.camera[1 - round(CAMERA_T / self.dt):] + [lead.dRel]
    if len(self.camera) < round(CAMERA_T / self.dt):
      return 0.0
    camera = float(np.median(self.camera))
    if self.camera_start is None:
      self.camera_start = camera
    before = self.camera_moved
    moved = camera - self.camera_start
    self.camera_moved = max(moved - CAMERA_NOISE, 0.0) if moved > -CAMERA_NOISE else moved  # rather too little than too near
    return self.camera_moved - before

  def update(self, v_ego: float, lead, step: int, level: int) -> bool:
    """Every frame, also without a target. Then mean, low and high (80% between them) hold the distance if it returns True"""
    if step == 0:
      self.lost += self.dt
      if self.lost > LOST_T or not self.step:
        self.reset()
        return False
      step = self.step
    else:
      self.lost = 0.0
      self.jump = self.jump + self.dt if self.step and abs(step - self.step) >= JUMP else 0.0
      if not self.step or self.jump >= JUMP_T:
        self.reset(step)
      elif self.jump:
        step = self.step
    self.step = step

    v_lead = 0.0
    if v_ego < STANDING_V:
      self.distance += self._moved(lead)
    else:
      self.leave()
      v_lead = lead.vLead if lead.status and abs(lead.vLead) >= LEAD_STOPPED_V else 0.0
      self.distance += (v_lead - v_ego) * self.dt
    fit = np.searchsorted(step_limits(v_ego, level), self.distance, side='right') + 1
    if self.smooth is None:
      self.smooth = fit.astype(float)
    self.smooth += (fit - self.smooth) * min(self.dt / np.interp(v_ego, SMOOTH_V, SMOOTH_T), 1.0)
    error = np.maximum(np.abs(self.smooth - step) - 0.5, 0.0)

    chance = self._chance()
    self.wrong = self.wrong + self.dt if float(chance @ error) > WRONG else 0.0
    if self.wrong > WRONG_T:
      self.reset(step)
      return False

    loss = error / STEP_LOSS
    if lead.status:
      camera = np.maximum(np.maximum(lead.dRel - CAMERA_MORE - self.distance, self.distance - lead.dRel - CAMERA_LESS), 0.0)
      loss += (camera / CAMERA_STD) ** 2
    self.settle = SETTLE_T if v_lead else max(self.settle - self.dt, 0.0)
    if v_ego >= STANDING_V:
      self.score *= 1 - self.dt / (MOVING_MEMORY_T if self.settle > 0 else MEMORY_T)
    self.score -= loss * self.dt
    self.score -= self.score.max()

    chance = self._chance()
    total = np.cumsum(chance)
    self.mean = float(chance @ self.distance)
    self.low = float(self.distance[np.searchsorted(total, 0.1)])
    self.high = float(self.distance[min(np.searchsorted(total, 0.9), len(total) - 1)])
    self.valid = True
    return True

  def _chance(self):
    chance = np.exp(self.score) * (self.distance > 0.3)
    total = chance.sum()
    return chance / total if total > 0 else np.full(len(chance), 1 / len(chance))
