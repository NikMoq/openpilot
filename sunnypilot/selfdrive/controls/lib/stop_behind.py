"""One level stop behind a standing car, and no moves until it has gone about a metre.

The planner stops at 4.8 m by the camera and the model even earlier, while the camera shows 0-3.5 m less than there is:
the car stood 5-7.7 m away and then crept up. Here the distance comes from the radar steps and the travelled way
(radar_gap.py), and the car brakes evenly for a place so near that no car from the next lane fits in between (the owner's choice).
Without a radar target, with an uncertain distance or with a model that brakes much harder the usual plan decides.
"""
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.radar_gap import RadarGap

RADAR_MORE = 0.7       # m the radar scale shows more than there is between the bumpers: 0.4-1.1 by the licence plates of two
                       # cars on the video of 22.12.2026, with 1.6 m from the camera to the front bumper
STAND_GAP = 1.5        # m between the bumpers
SURE_GAP = 1.2         # m even if the car ahead is as near as it can be
PULL_UP = 0.8          # m more than that: pull up; less: stand
PULL_UP_WAIT_T = 1.0   # s
MAX_V = 5.0            # m/s, above it only the usual plan
MAX_SPREAD = 3.0       # m between the nearest and the farthest possible distance
MIN_LEAD_PROB = 0.9
LEAD_STANDS_V = (0.5, 0.8)   # m/s of the car ahead to begin and to go on, both cars stand
LEAD_STOPPING_V = (1.0, 1.2) # the same while the car still rolls and the one ahead does not speed up
LEAD_ACCEL = 0.3       # m/s2
MODEL_MARGIN = (1.0, 1.3)  # m/s2 the model brakes harder than needed (0.4-0.8 behind a standing car): it sees something else
MODEL_BRAKE = (-0.8, -0.65)  # m/s2 and per m/s: never as much behind a standing car alone
CUT_IN, CUT_IN_T = 1.0, 1.0  # m the camera distance drops beyond the travelled way within a second
MIN_CAMERA_GAP = 0.7   # m
CAMERA_LESS, CAMERA_MORE = 4.5, 2.0  # m the camera may show less or more: beyond that they see different cars
DELAY = 0.3            # s until the brakes follow
BRAKE = 0.5            # m/s2, weaker than that: roll on first
CREEP_V, CREEP_BRAKE, CREEP_GAIN, CREEP_ACCEL = 1.4, 0.4, 0.8, 0.4
END_V, END_BRAKE = 0.7, (-0.7, -0.35)  # the last half metre: one level request, more only if the car does not slow down
JERK_UP, JERK_DOWN = 2.5, 3.0  # m/s3
STOP_V = 0.3           # m/s
START_TIMEOUT = 4.0    # s without a move


class StopBehind:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.gap = RadarGap(dt)
    self.travel = 0.0
    self.camera = []       # camera distance plus the travelled way, the last second
    self.stuck_step = 0    # the car did not move at this step: no new try until it changes
    self.reset()

  def reset(self):
    self.accel = None
    self.should_stop = False
    self.wait = 0.0
    self.pulling = False
    self.pull_t = 0.0
    self.end = None        # the level request of the last half metre

  def _cut_in(self, lead):
    self.camera.append(lead.dRel + self.travel if lead.status else None)
    del self.camera[:-round(CUT_IN_T / self.dt)]
    seen = [x for x in self.camera if x is not None]
    return bool(seen) and lead.status and max(seen) - seen[-1] > CUT_IN

  def _left(self):
    return min(self.gap.mean - STAND_GAP, self.gap.low - SURE_GAP) - RADAR_MORE

  def _brake(self, CS, left):
    """Level braking that ends at the place to stop, from where the car will be when the brakes follow"""
    v = max(CS.vEgo + CS.aEgo * DELAY, 0.0)
    left -= (CS.vEgo + v) / 2 * DELAY
    return max(-v ** 2 / (2 * max(left, 0.05)), -0.8 - 0.5 * CS.vEgo)

  def _roll(self, CS, left):
    speed = min((2 * CREEP_BRAKE * max(left, 0.0)) ** 0.5, CREEP_V)
    return min(CREEP_GAIN * (speed - CS.vEgo - CS.aEgo * DELAY), CREEP_ACCEL)

  def update(self, active: bool, CS, lead, step: int, level: int, plan: float, model: float) -> float | None:
    """Acceleration and should_stop for a standing car ahead, None when the usual plan decides.

    step, level: radar gap and distance setting; plan: the usual request; model: the request of the driving model"""
    self.travel += max(CS.vEgo, 0.0) * self.dt
    seen = self.gap.update(CS.vEgo, lead, step, level)
    cut_in = self._cut_in(lead)
    if step != self.stuck_step or not CS.standstill:
      self.stuck_step = 0

    speeds = LEAD_STANDS_V if CS.standstill or lead.aLeadK > LEAD_ACCEL else LEAD_STOPPING_V
    standing = lead.status and lead.modelProb > MIN_LEAD_PROB and abs(lead.vLead) < speeds[self.accel is not None]
    if (not (active and seen and standing) or cut_in or CS.gasPressed or CS.brakePressed or CS.stockAeb or CS.stockFcw or
        CS.vEgo > MAX_V or self.gap.high - self.gap.low > MAX_SPREAD or
        not -CAMERA_MORE < self.gap.mean - lead.dRel < CAMERA_LESS):
      self.reset()
      return None

    left = self._left()
    if CS.standstill and not self.pulling:
      self.wait = self.wait + self.dt if left >= PULL_UP and lead.dRel > MIN_CAMERA_GAP and not self.stuck_step else 0.0
      if self.wait < PULL_UP_WAIT_T:
        self.accel, self.should_stop = min(plan, 0.0), True
        return self.accel
      self.pulling, self.pull_t, self.accel = True, 0.0, 0.0

    if self.pulling:
      self.pull_t = self.pull_t + self.dt if CS.standstill else 0.0
      if self.pull_t > START_TIMEOUT or (CS.standstill and left < PULL_UP / 2):
        self.stuck_step = step if self.pull_t > START_TIMEOUT else 0
        self.reset()
        self.accel, self.should_stop = min(plan, 0.0), True
        return self.accel
      if not CS.standstill and left < PULL_UP / 2:
        self.pulling = False  # on the way: from here it is a usual stop

    brake = self._brake(CS, left)
    if model < brake - MODEL_MARGIN[self.accel is not None] or model < MODEL_BRAKE[0] + MODEL_BRAKE[1] * CS.vEgo:
      self.reset()
      return None

    want = brake
    if brake > -BRAKE:
      share = min(max((-brake / BRAKE - 0.6) / 0.4, 0.0), 1.0)  # no jump between rolling and braking
      want = share * brake + (1 - share) * max(self._roll(CS, left), brake)
    if CS.standstill or CS.vEgo > END_V + 0.1:
      self.end = None
    elif self.end is None and CS.vEgo < END_V and brake < END_BRAKE[1]:
      self.end = max(brake, END_BRAKE[0])
    if self.end is not None:
      want = min(self.end, brake)
    if lead.dRel < MIN_CAMERA_GAP:
      want = min(want, -BRAKE)

    last = plan if self.accel is None else self.accel
    self.accel = min(max(want, last - JERK_DOWN * self.dt), last + JERK_UP * self.dt)
    self.should_stop = CS.vEgo < STOP_V and self.accel < 0.1 and not (self.pulling and CS.standstill)
    return self.accel
