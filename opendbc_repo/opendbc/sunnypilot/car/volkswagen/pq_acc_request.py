"""Shape of the ACC request on the PQ35 Caddy, as the stock radar sends it (18.12.2026 drives, 110k frames).

Braking: no tolerance (ACS_zul_Regelabw 0) and a jerk limit (ACS_max_AendGrad) that grows with the request, about 1.4 of it.
Stopping: the request stays level or gets weaker while the car rolls to a halt and goes to the hold (-2.0, tolerance 0.2,
jerk 4.0) about half a second after the wheels stop. openpilot's own ramp makes it stronger just before the halt, a jolt.
Driving off: one level request (0.20, jerk 1.8) until the hold of the brake module is gone, more only after that. With a
stronger one the engine drops its ACC braking (Motor_Bremse), and a request to brake that brings it back within 0.1 s of
the hold's end leaves the module without pressure for 1.5-2.8 s and without its next hold (22.12.2026, 15:55 and 18:33).
From 0.3 s on it always worked (all drives and CAN records). A weaker or a braking request passes at once.
"""
HOLD_ACCEL = -2.0
HOLD_DELAY = 0.5      # s at a standstill before the hold
ROLL_TIME = 1.0       # s the request may stay level while the car still rolls, then openpilot's ramp counts (downhill)
ROLL_ACCEL = (-1.0, -0.3)
TOLERANCE, JERK = 0.2, 3.0
HOLD_JERK = 4.0
BRAKE_JERK_GAIN, JERK_MAX = 1.4, 5.0
START_ACCEL, START_JERK = 0.2, 1.8
RELEASED_TIME = 0.4   # s without the hold while the car rolls: the module switches it off and on every 20 ms meanwhile
START_TIMEOUT = 3.0   # s without the hold and without a move (uphill): ask for more; the stock radar needed up to 2.5 s


class PQAccRequest:
  def __init__(self, dt: float):
    self.dt = dt
    self.start = None      # the most to ask for while the car drives off
    self.released = 0.0
    self.reset()

  def reset(self) -> None:
    self.entry = None
    self.rolling = 0.0
    self.standing = 0.0
    self.holding = False

  def drive_off(self, accel: float, standstill: bool, hold: bool) -> float:
    if (standstill and accel <= 0.0) or (self.start is None and (standstill or hold)):
      self.start, self.released = START_ACCEL, 0.0
    if self.start is None:
      return accel
    self.released = 0.0 if hold else self.released + self.dt
    if self.released > (START_TIMEOUT if standstill else RELEASED_TIME):
      self.start += START_JERK * self.dt
      if not standstill and self.start >= accel:
        self.start = None
        return accel
    return min(accel, self.start)

  def update(self, accel: float, stopping: bool, standstill: bool, hold: bool = False) -> tuple[float, float, float]:
    """The request, its tolerance and jerk limit for the ACC frame. hold: the brake module holds the car"""
    accel = self.drive_off(accel, standstill, hold)
    if not stopping:
      self.reset()
      if self.start is not None and accel > 0.0:
        return accel, TOLERANCE, START_JERK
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
