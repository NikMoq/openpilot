"""Shape of the ACC request on the PQ35 Caddy, as the stock radar sends it (18.12.2026 drives, 110k frames).

Braking: no tolerance (ACS_zul_Regelabw 0) and a jerk limit (ACS_max_AendGrad) that grows with the request, about 1.4 of it.
Stopping: the request stays level or gets weaker while the car rolls to a halt and goes to the hold (-2.0, tolerance 0.2,
jerk 4.0) about half a second after the wheels stop. openpilot's own ramp makes it stronger just before the halt, a jolt.
"""
HOLD_ACCEL = -2.0
HOLD_DELAY = 0.5      # s at a standstill before the hold
ROLL_TIME = 1.0       # s the request may stay level while the car still rolls, then openpilot's ramp counts (downhill)
ROLL_ACCEL = (-1.0, -0.3)
TOLERANCE, JERK = 0.2, 3.0
HOLD_JERK = 4.0
BRAKE_JERK_GAIN, JERK_MAX = 1.4, 5.0


class PQAccRequest:
  def __init__(self, dt: float):
    self.dt = dt
    self.reset()

  def reset(self) -> None:
    self.entry = None
    self.rolling = 0.0
    self.standing = 0.0
    self.holding = False

  def update(self, accel: float, stopping: bool, standstill: bool) -> tuple[float, float, float]:
    """The request, its tolerance and jerk limit for the ACC frame"""
    if not stopping:
      self.reset()
    else:
      if self.entry is None:
        self.entry = min(max(accel, ROLL_ACCEL[0]), ROLL_ACCEL[1]) if accel > ROLL_ACCEL[0] else accel
      if standstill:
        self.standing += self.dt
        self.holding = self.holding or self.standing > HOLD_DELAY
      else:
        self.standing = 0.0
        self.rolling += self.dt
      if self.holding:  # also when the car starts to roll on a slope
        return min(accel, HOLD_ACCEL), TOLERANCE, HOLD_JERK
      accel = self.entry if self.rolling <= ROLL_TIME else min(accel, self.entry)

    if accel < 0.0:
      return accel, 0.0, min(max(JERK, -BRAKE_JERK_GAIN * accel), JERK_MAX)
    return accel, TOLERANCE, JERK
