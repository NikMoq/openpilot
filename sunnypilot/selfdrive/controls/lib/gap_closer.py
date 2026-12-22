"""Pull up to a stopped car ahead when the radar shows a large gap.

The model and the camera hold the car wherever it first stopped, and the camera distance stays put when the car ahead
rolls on slowly (22.12.2026: 4.2 m shown for a car about 8 m away). The PQ radar keeps sending its measured gap in
standby, in steps: at a standstill step 2 is up to about 4 m, 3 up to 6.5-7, 4 up to about 8, 5 up to about 10.
The car creeps until the radar shows step 2; the camera has to see the car ahead as well and gives the nearest limit.
"""
from openpilot.common.realtime import DT_MDL

NEAR_STEP = 2            # close enough: stop here
WAIT_T = 1.0             # s both cars stand still and the gap stays large before pulling up
ROLL_V = 1.2             # m/s still rolling to a halt behind a stopped car: go on at creep speed instead of stopping first
ROLL_WAIT_T = 0.3        # s
MIN_VISION_GAP = 2.2     # m by the camera, whatever the radar says
START_VISION_GAP = 3.0
MIN_LEAD_PROB = 0.9
LEAD_STOPPED_V = 0.4     # m/s
CUT_IN = 1.0             # m the camera distance drops beyond the travelled way: something else is in front
MAX_TRAVEL = 7.0         # m
MAX_T = 15.0             # s
START_TIMEOUT = 4.0      # s without a move
CREEP_V = {3: 0.6}       # m/s
CREEP_V_FAR = 0.9
START_ACCEL = (0.4, 1.1) # the car releases its brakes about 1 s after the request
START_RAMP = 0.6         # m/s3
SPEED_GAIN = 1.0
ACCEL_LIMITS = (-0.8, 0.5)
STOP_ACCEL = -0.7


class GapCloser:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.stuck_step = 0  # the car did not move at this step: no new try until the gap changes
    self.reset()

  def reset(self):
    self.wait = 0.0
    self.creeping = False
    self.braking = False
    self.t = 0.0
    self.travel = 0.0
    self.moved = False
    self.start_gap = 0.0

  def _lead_ok(self, lead, step):
    return lead.status and lead.modelProb > MIN_LEAD_PROB and abs(lead.vLead) < LEAD_STOPPED_V and step > 0

  def update(self, active: bool, CS, lead, step: int) -> float | None:
    """Acceleration to pull up with, None when the usual plan decides. step: radar gap, 0 without a target"""
    if not active or CS.gasPressed or CS.brakePressed or CS.stockAeb or CS.stockFcw:
      self.reset()
      return None

    if step != self.stuck_step or not CS.standstill:
      self.stuck_step = 0

    if self.braking:
      if CS.standstill:
        self.reset()
      return STOP_ACCEL if self.braking else None

    if not self.creeping:
      ready = ((CS.standstill or CS.vEgo < ROLL_V) and self._lead_ok(lead, step) and step > NEAR_STEP and
               lead.dRel > START_VISION_GAP and not self.stuck_step)
      self.wait = self.wait + self.dt if ready else 0.0
      if self.wait < (WAIT_T if CS.standstill else ROLL_WAIT_T):
        return None
      self.reset()
      self.creeping = True
      self.start_gap = lead.dRel

    self.t += self.dt
    self.travel += max(CS.vEgo, 0.0) * self.dt
    self.moved = self.moved or not CS.standstill
    self.start_gap = max(self.start_gap, lead.dRel + self.travel)

    if lead.status and lead.vLead >= LEAD_STOPPED_V:
      self.reset()  # the car ahead drives off: the usual plan follows it
      return None

    done = (not self._lead_ok(lead, step) or step <= NEAR_STEP or lead.dRel < MIN_VISION_GAP or
            lead.dRel < self.start_gap - self.travel - CUT_IN or
            self.travel > MAX_TRAVEL or self.t > MAX_T or (not self.moved and self.t > START_TIMEOUT))
    if done:
      moved = self.moved
      self.stuck_step = 0 if moved else step
      self.reset()
      self.braking = moved
      return STOP_ACCEL if moved else None

    if not self.moved:
      return min(START_ACCEL[0] + START_RAMP * self.t, START_ACCEL[1])
    speed = min(CREEP_V.get(step, CREEP_V_FAR), 0.2 + 0.4 * (lead.dRel - MIN_VISION_GAP))  # slower towards the camera limit
    accel = SPEED_GAIN * (speed - CS.vEgo)
    return min(max(accel, ACCEL_LIMITS[0]), ACCEL_LIMITS[1])
