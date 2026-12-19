"""Universal PQ cruise button layout: how THIS car's cruise answers each button, learned from its own feedback.

PQ cars do not all answer the stock GRA buttons alike (road logs 18.12.2026):
- short Caddy (stock ACC): RES = +1, SET = -1, UP = next decade, DOWN = previous decade (on a decade);
- Caddy Maxi CNG (GRA cruise): UP = +1, RES = nothing (727 presses, 726 without change), SET = takes the
  current speed (not a step).
One fixed layout either overshoots or never moves (the Maxi stayed at 120 behind a camera instead of 123).

Each button has an effect: FINE (one km/h toward its direction), DECADE (to the next ten), NONE (no change),
OTHER (any other answer: unusable for stepping) or UNKNOWN. A known car starts from its observed layout;
an unknown one starts from the short-Caddy layout. Every completed or timed-out press updates the effect of
its button from the actual setpoint change, so a car that answers differently is corrected within one or two
presses and never pressed with a button that does not move it toward the target.
Pure; no params, messaging or CAN.
"""
from __future__ import annotations

from enum import Enum

from .pq_button_selection import PQButton, _valid_display_speed


class Effect(Enum):
  UNKNOWN = "unknown"
  FINE = "fine"
  DECADE = "decade"
  NONE = "none"
  OTHER = "other"


UP_BUTTONS: tuple[PQButton, ...] = ("UP", "RES")
DOWN_BUTTONS: tuple[PQButton, ...] = ("DOWN", "SET")
DIRECTION = {"UP": 1, "RES": 1, "DOWN": -1, "SET": -1}

ACC_DECADE = {"RES": Effect.FINE, "SET": Effect.FINE, "UP": Effect.DECADE, "DOWN": Effect.DECADE}
GRA_FINE = {"UP": Effect.FINE, "DOWN": Effect.FINE, "RES": Effect.NONE, "SET": Effect.OTHER}
KNOWN_LAYOUTS = {
  "VOLKSWAGEN_CADDY_MAXI_10_20_CNG": GRA_FINE,
}
DEFAULT_LAYOUT = ACC_DECADE
NONE_AFTER = 2   # presses without any change before a button counts as NONE
LAYOUTS = (ACC_DECADE, GRA_FINE)


class PQButtonModel:
  def __init__(self, fingerprint: str | None = None):
    self.effects: dict[str, Effect] = dict(KNOWN_LAYOUTS.get(fingerprint or "", DEFAULT_LAYOUT))
    self._no_change: dict[str, int] = {b: 0 for b in DIRECTION}
    self.verified: set[str] = set()   # buttons whose effect this car has shown (the rest is assumed)

  # ------------------------------------------------------------- learning
  def observe(self, button: PQButton, baseline: int, result: int | None) -> None:
    """One finished press: setpoint before and after (None = no change seen before the deadline)."""
    if button not in DIRECTION:
      return
    before = self.effects[button]
    self._learn(button, baseline, result)
    if self.effects[button] != before or button in self.verified or self._no_change[button] == 0:
      self.verified.add(button)
    self._reassume()

  def _reassume(self) -> None:
    """Unverified buttons follow the known layout that fits every verified one (a car is one or the other)."""
    if not self.verified:
      return
    for layout in LAYOUTS:
      if all(layout[b] == self.effects[b] for b in self.verified):
        for b in DIRECTION:
          if b not in self.verified:
            self.effects[b] = layout[b]
        return
    for b in DIRECTION:              # fits no known layout: try the unverified buttons from scratch
      if b not in self.verified:
        self.effects[b] = Effect.UNKNOWN

  def _learn(self, button, baseline, result) -> None:
    if result is None or result == baseline:
      self._no_change[button] += 1
      if self._no_change[button] >= NONE_AFTER:
        self.effects[button] = Effect.NONE
      return
    self._no_change[button] = 0
    step = result - baseline
    sign = DIRECTION[button]
    if step * sign <= 0:
      self.effects[button] = Effect.OTHER                 # moved the wrong way (e.g. SET = current speed)
    elif abs(step) == 1:
      # +1 landing on a decade fits both FINE and DECADE: keep a DECADE belief, learn FINE otherwise.
      if not (self.effects[button] == Effect.DECADE and result % 10 == 0):
        self.effects[button] = Effect.FINE
    elif result % 10 == 0 and abs(step) <= 10:
      self.effects[button] = Effect.DECADE
    else:
      self.effects[button] = Effect.OTHER

  # ------------------------------------------------------------- selection
  def select(self, target: int | float, current: int | float, speed_unit: str) -> PQButton | None:
    """The button that moves the setpoint toward target without passing it, or None."""
    if speed_unit != "kph" or not _valid_display_speed(target) or not _valid_display_speed(current):
      return None
    target, current = int(target), int(current)
    if target == current:
      return None
    up = target > current
    buttons = UP_BUTTONS if up else DOWN_BUTTONS
    # A decade jump when it lands on or before the target.
    for b in buttons:
      if self.effects[b] == Effect.DECADE:
        if up and (current // 10 + 1) * 10 <= target:
          return b
        if not up and current % 10 == 0 and ((current - 1) // 10) * 10 >= target:
          return b
    # One km/h at a time with a button known to do it.
    for b in buttons:
      if self.effects[b] == Effect.FINE:
        return b
    # Nothing known to step finely: try a button not yet ruled out (never a DECADE one that would overshoot).
    for b in buttons:
      if self.effects[b] == Effect.UNKNOWN:
        return b
    return None
