"""Shape of the ACC request on the PQ35 Caddy, as the stock radar sends it (18.12.2026 drives, 110k frames).

Braking: no tolerance (ACS_zul_Regelabw 0) and a jerk limit (ACS_max_AendGrad) that grows with the request, about 1.4 of it.
Stopping: the request stays level or gets weaker while the car rolls to a halt and goes to the hold (-2.0, tolerance 0.2,
jerk 4.0) about half a second after the wheels stop. openpilot's own ramp makes it stronger just before the halt, a jolt.
Driving off: one level request (0.20, jerk 1.8) until the hold of the brake module is gone, more only after that. With a
stronger one the engine drops its ACC braking (Motor_Bremse), and a request to brake that brings it back within 0.1 s of
the hold's end leaves the module without pressure for 1.5-2.8 s and without its next hold (22.12.2026, 15:55 and 18:33).
From 0.3 s on it always worked (all drives and CAN records). A weaker or a braking request passes at once.
Not driven off (a kerb, a slope, too little gas): the module counts the time at a standstill with the ACC on and without its
hold, up at a standstill, down in the hold, unchanged while rolling and gone once the engine stops braking for the ACC. At 1.4 s
it stores 01314 and drops the ACC, nobody holds the car. The same count runs here and asks for the hold in time, then the car
tries again with more gas.
"""
HOLD_ACCEL = -2.0
HOLD_DELAY = 0.5      # s at a standstill before the hold
ROLL_TIME = 1.0       # s the request may stay level while the car still rolls, then openpilot's ramp counts (downhill)
ROLL_ACCEL = (-1.0, -0.3)
TOLERANCE, JERK = 0.2, 3.0
HOLD_JERK = 4.0
BRAKE_JERK_GAIN, JERK_MAX = 1.4, 5.0
WAIT_FOR_RELEASE = True  # False once the brake module has RC06: no more gas before the hold is gone is a workaround for RC05
START_ACCEL, START_JERK = 0.2, 1.8
FREE_START_JERK = 2.5 # without the wait: the most a driving mode asks for (lead_launch.py)
RELEASED_TIME = 0.4   # s without the hold: the module switches it off and on every 20 ms until the wheels turn
UNHELD_TIME = 0.9     # s at a standstill without the hold (up to 0.88 s in 104 starts that went well), then ask for it again
HELD_TIME = 0.5       # s in the hold before the next try, longer until the module's count is back at zero
RETRY_ACCEL = 0.5     # m/s2 more with each try
TRIES = 3             # then the car stays in the hold until the driver or the plan decides otherwise
FREE_TIME = 0.2       # s rolling with the engine out of its ACC braking before the count is dropped: longer than the frames can be apart


class PQAccRequest:
  def __init__(self, dt: float):
    self.dt = dt
    self.start = None      # the most to ask for while the car drives off
    self.released = 0.0
    self.unheld = 0.0      # the count of the brake module
    self.free = 0.0
    self.hold_again = False
    self.held = 0.0
    self.tries = 0
    self.moving = 0.0
    self.reset()

  def reset(self) -> None:
    self.entry = None
    self.rolling = 0.0
    self.standing = 0.0
    self.holding = False

  def not_driven_off(self, accel: float, active: bool, stopping: bool, standstill: bool, hold: bool, stands: bool, engine: bool) -> bool:
    """The car stood too long without the hold: ask for it before the brake module gives up"""
    self.moving = 0.0 if standstill else self.moving + self.dt
    self.free = self.free + self.dt if not stands and not engine else 0.0
    if self.free > FREE_TIME:
      self.unheld = 0.0
    elif stands or not active:
      self.unheld = max(self.unheld + (self.dt if active and not hold else -self.dt), 0.0)
    if not active:
      self.hold_again, self.tries = False, 0
    elif stopping:  # the plan stops, too: the hold stays, a new wish to go waits until the module's count is back at zero
      self.holding = self.holding or self.hold_again
      self.held += self.dt if hold else 0.0
      self.hold_again, self.tries = self.hold_again and self.unheld > 0.0, 0
    elif self.hold_again:
      self.held += self.dt if hold else 0.0
      if self.held > HELD_TIME and self.unheld <= 0.0 and accel > 0.0 and self.tries < TRIES:
        self.hold_again = False
        self.start, self.released = START_ACCEL + RETRY_ACCEL * self.tries, 0.0
    elif self.moving > ROLL_TIME:
      self.tries = 0
    elif stands and self.unheld > UNHELD_TIME:
      self.hold_again, self.held = True, 0.0
      self.tries += 1
    return self.hold_again

  def drive_off(self, accel: float, standstill: bool, hold: bool) -> float:
    if (standstill and accel <= 0.0) or (self.start is None and (standstill or (hold and WAIT_FOR_RELEASE))):
      self.start, self.released = START_ACCEL, 0.0
    elif self.start is not None:
      self.released = 0.0 if hold and WAIT_FOR_RELEASE else self.released + self.dt
      if self.released > RELEASED_TIME or not WAIT_FOR_RELEASE:
        self.start += (START_JERK if WAIT_FOR_RELEASE else FREE_START_JERK) * self.dt
        if not standstill and self.start >= accel:
          self.start = None
    return accel if self.start is None else min(accel, self.start)

  def update(self, accel: float, stopping: bool, standstill: bool, hold: bool = False, active: bool = True,
             stands: bool | None = None, engine: bool = True) -> tuple[float, float, float]:
    """The request, its tolerance and jerk limit for the ACC frame, which also has to carry the wish to stand while hold_again.

    hold: the brake module holds the car, active: we drive, stands: the module's own standstill, by which it counts. The wheel
    speed stays at zero 0.34 s longer (median, at most 2 s). engine: the engine brakes for the ACC (MOB_Freigabe)"""
    if self.not_driven_off(accel, active, stopping, standstill, hold, standstill if stands is None else stands, engine):
      self.reset()
      return min(accel, HOLD_ACCEL), TOLERANCE, HOLD_JERK

    accel = self.drive_off(accel, standstill, hold)
    if not stopping:
      self.reset()
      if self.start is not None and accel > 0.0:
        return accel, TOLERANCE, START_JERK if WAIT_FOR_RELEASE else FREE_START_JERK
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
