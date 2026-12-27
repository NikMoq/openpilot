"""Drive off together with the car ahead.

The planner waits until the gap reaches its own standing distance (4.8 m), so from a normal 3 m stop the car first crawled
and then chased: 22.12.2026, 7 km/h against 15 after 6 s, the gap grew from 4 to 27 m, then almost full throttle.
The driving model asks for about as much as the car already does, so it may forbid or brake, but the driving mode sets the pace.
Only below 8 m/s, only while the car ahead is faster and not braking, never against the model's stop or the set speed.
From a standstill only after the car ahead has gone half a metre: a shorter move is not worth releasing the brakes.
"""
from cereal import log
from openpilot.common.realtime import DT_MDL

MIN_LEAD_PROB = 0.9
START_DV = 0.5         # m/s the car ahead is faster by, to begin
KEEP_DV = 0.1
MOVED = 0.5            # m
MIN_GAP = 2.0          # m
STAND_GAP = 3.0        # m
GAP_GAIN = 0.25
START_ACCEL = 0.2      # m/s2, the first request of the stock radar
CONFIRM_T = 0.15       # s
FADE_V = (5.0, 8.0)    # m/s
LEAD_BRAKING = -0.3    # m/s2

Personality = log.LongitudinalPersonality


def get_pace(personality=Personality.standard):
  """The highest request in m/s2, its rise in m/s3 and the share of the speed difference to ask for.

  A person takes about 1.9 m/s2, the wheels held up to 2.1 on a dry road; the car does about 70 % of the request."""
  if personality == Personality.relaxed:
    return 1.2, 1.5, 0.6
  elif personality == Personality.standard:
    return 1.6, 2.0, 0.8
  elif personality == Personality.aggressive:
    return 2.0, 2.5, 0.8
  else:
    raise NotImplementedError("Longitudinal personality not supported")


class LeadLaunch:
  def __init__(self, dt=DT_MDL):
    self.dt = dt
    self.moved = 0.0
    self.reset()

  def reset(self):
    self.t = 0.0
    self.accel = 0.0
    self.on = False

  def update(self, active: bool, CS, lead, plan: float, limit: float, personality=Personality.standard, t_follow: float = 1.45) -> float | None:
    """At least this acceleration, None when the usual plan decides. plan: its request, limit: the lowest of model and cruise,
    t_follow: the distance in s the planner keeps in this driving mode"""
    if CS.vEgo > 0.1 or not lead.status or lead.vLead < KEEP_DV:
      self.moved = 0.0
    else:
      self.moved += lead.vLead * self.dt
    ok = (active and not (CS.gasPressed or CS.brakePressed or CS.stockAeb or CS.stockFcw) and
          lead.status and lead.modelProb > MIN_LEAD_PROB and lead.dRel > MIN_GAP and lead.aLeadK > LEAD_BRAKING and
          CS.vEgo < FADE_V[1] and limit > 0.0 and lead.vLead - CS.vEgo > (KEEP_DV if self.on else START_DV) and
          (CS.vEgo > 0.1 or self.moved >= MOVED))
    if not ok:
      self.reset()
      return None
    self.t += self.dt
    if self.t < CONFIRM_T:
      return None

    max_accel, jerk, speed_gain = get_pace(personality)
    if not self.on:
      self.on = True
      self.accel = max(plan, START_ACCEL - jerk * self.dt)
    want = speed_gain * (lead.vLead - CS.vEgo) + GAP_GAIN * (lead.dRel - STAND_GAP - t_follow * CS.vEgo)
    fade = min(max((FADE_V[1] - CS.vEgo) / (FADE_V[1] - FADE_V[0]), 0.0), 1.0)
    want = min(max(want, 0.0), max_accel) * fade
    self.accel = min(want, self.accel + jerk * self.dt)
    return self.accel if self.accel > plan else None
