"""Universal PQ cruise button layout: how THIS car's cruise answers each button, learned from its own feedback.

PQ cars do not all answer the stock GRA buttons alike (road logs 18.12.2026):
- short Caddy (stock ACC): RES = +1, UP = next decade, DOWN = previous decade (also between decades: 88 -> 80).
  SET is not a step: on 18.12.2026 it answered -1, on 17.12 and 22.12 it took the current speed (80 -> 85 at 78 km/h,
  80 -> 52 at 47, 90 -> 88 at 81). It is not used; a target between decades is reached by DOWN, then RES;
- Caddy Maxi CNG (GRA cruise): UP = +1, RES = nothing (727 presses, 726 without change), SET = takes the
  current speed (not a step).
One fixed layout either overshoots or never moves (the Maxi stayed at 120 behind a camera instead of 123).

Held presses (UP_HOLD / DOWN_HOLD) are separate buttons on the same GRA bits, held HOLD_TEN_MS * 10 ms by
the Panda (firmware status version 2+). The Maxi answers a held UP (road logs 21.12.2026) with +1 at ~0.09 s,
then the next decade at ~0.57 s (100 -> 101 -> 110, 92 -> 93 -> 100), then +10 every ~0.48 s; a 0.7 s hold
therefore lands on the decade after (current + 1). An ACC stalk has its own decade move and needs no hold:
its held answer stays unknown and is never tried while a decade button exists.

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


SHORT_BUTTONS: tuple[PQButton, ...] = ("RES", "SET", "UP", "DOWN")
HOLD_BUTTONS: tuple[PQButton, ...] = ("UP_HOLD", "DOWN_HOLD")
UP_BUTTONS: tuple[PQButton, ...] = ("UP", "RES", "UP_HOLD")
DOWN_BUTTONS: tuple[PQButton, ...] = ("DOWN", "SET", "DOWN_HOLD")
DIRECTION = {"UP": 1, "RES": 1, "DOWN": -1, "SET": -1, "UP_HOLD": 1, "DOWN_HOLD": -1}

# Panda A9 encoding: GRA button id (1=UP, 2=DOWN, 3=SET, 4=RES) and hold time in 10 ms (0 = short press).
BUTTON_ID = {"UP": 1, "DOWN": 2, "SET": 3, "RES": 4, "UP_HOLD": 1, "DOWN_HOLD": 2}
HOLD_TEN_MS = 70           # 0.7 s: past the Maxi decade jump (~0.57 s), well before the next one (~1.05 s)
HOLD_FIRMWARE_VERSION = 2  # Panda ICBM status version that accepts held presses
DIP_MIN_GAP = 3           # no fine step down: go below the target and climb back only when at least this far above it
MIN_SET_SPEED = 30        # lowest setpoint of the stock ACC
UNKNOWN_HOLD_MIN_GAP = 20  # an untried hold is pressed only this far from the target (km/h)


def hold_ten_ms(button: str) -> int:
  return HOLD_TEN_MS if button in HOLD_BUTTONS else 0


def hold_s(button: str) -> float:
  return hold_ten_ms(button) / 100.0


def decade_below(current: int) -> int:
  return ((current - 1) // 10) * 10


def hold_landing(button: str, current: int) -> int:
  """Where a DECADE hold lands: one step first, then the decade beyond that."""
  if DIRECTION[button] > 0:
    return ((current + 1) // 10 + 1) * 10
  return ((current - 2) // 10) * 10


ACC_DECADE = {"RES": Effect.FINE, "SET": Effect.OTHER, "UP": Effect.DECADE, "DOWN": Effect.DECADE,
              "UP_HOLD": Effect.UNKNOWN, "DOWN_HOLD": Effect.UNKNOWN}
GRA_FINE = {"UP": Effect.FINE, "DOWN": Effect.FINE, "RES": Effect.NONE, "SET": Effect.OTHER,
            "UP_HOLD": Effect.DECADE, "DOWN_HOLD": Effect.DECADE}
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
    # Set by the caller from the live Panda status: held presses exist only on firmware that knows them.
    self.hold_supported = False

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
    """Unverified buttons follow the known layout that fits every verified short button (a car is one or the
    other). Held answers do not pick the layout: each is learned on its own."""
    verified_short = [b for b in SHORT_BUTTONS if b in self.verified]
    if not verified_short:
      return
    for layout in LAYOUTS:
      if all(layout[b] == self.effects[b] for b in verified_short):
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
    elif button in HOLD_BUTTONS:
      if result == hold_landing(button, baseline):
        self.effects[button] = Effect.DECADE
      elif abs(step) == 1:
        self.effects[button] = Effect.FINE                # the car ignores the hold: one step, like a tap
      else:
        self.effects[button] = Effect.OTHER               # repeats or lands elsewhere: never held again
    elif abs(step) == 1:
      # +1 landing on a decade fits both FINE and DECADE: keep a DECADE belief, learn FINE otherwise.
      if not (self.effects[button] == Effect.DECADE and result % 10 == 0):
        self.effects[button] = Effect.FINE
    elif result % 10 == 0 and abs(step) <= 10:
      self.effects[button] = Effect.DECADE
    else:
      self.effects[button] = Effect.OTHER

  # ------------------------------------------------------------- selection
  def _hold_fits(self, b, up, current, target) -> bool:
    """A held press only where its landing (with a decade of margin while unproven) stays within the target."""
    if not self.hold_supported:
      return False
    effect = self.effects[b]
    if effect == Effect.DECADE:
      landing = hold_landing(b, current)
      margin = 0 if b in self.verified else 10
      return landing + margin <= target if up else landing - margin >= target
    if effect == Effect.UNKNOWN:
      # Untried: only when this car knows no faster button this way and the target is far.
      faster = any(self.effects[o] == Effect.DECADE for o in (UP_BUTTONS if up else DOWN_BUTTONS) if o != b)
      return not faster and abs(target - current) >= UNKNOWN_HOLD_MIN_GAP
    return False

  def lowest_answer(self, button: str, baseline: int, target: int) -> int:
    """The lowest setpoint this press may lead to: a DOWN by a decade may pass the target on purpose (see select)."""
    lowest = min(baseline, target)
    if button == "DOWN" and self.effects[button] == Effect.DECADE:
      lowest = min(lowest, decade_below(baseline))
    return lowest

  def select(self, target: int | float, current: int | float, speed_unit: str) -> PQButton | None:
    """The button that moves the setpoint toward target, or None. Only a decrease may pass the target, and only when
    this car has no fine step down: one decade below, then up to the target by single steps."""
    if speed_unit != "kph" or not _valid_display_speed(target) or not _valid_display_speed(current):
      return None
    target, current = int(target), int(current)
    if target == current:
      return None
    up = target > current
    buttons = UP_BUTTONS if up else DOWN_BUTTONS
    # A decade jump when it lands on or before the target.
    for b in buttons:
      if b not in HOLD_BUTTONS and self.effects[b] == Effect.DECADE:
        if up and (current // 10 + 1) * 10 <= target:
          return b
        if not up and decade_below(current) >= target:
          return b
    # A held press that lands on a decade within the target.
    for b in buttons:
      if b in HOLD_BUTTONS and self._hold_fits(b, up, current, target):
        return b
    # One km/h at a time with a button known to do it.
    for b in buttons:
      if b not in HOLD_BUTTONS and self.effects[b] == Effect.FINE:
        return b
    # No fine step down: one decade below the target, RES climbs back to it. Staying above is how the car kept 80 at a
    # camera that asked for 75 (22.12.2026).
    if (not up and self.effects["DOWN"] == Effect.DECADE and current - target >= DIP_MIN_GAP and
        decade_below(current) >= MIN_SET_SPEED and any(self.effects[b] == Effect.FINE for b in UP_BUTTONS)):
      return "DOWN"
    # Nothing known to step finely: try a button not yet ruled out (never a DECADE one that would overshoot).
    for b in buttons:
      if b not in HOLD_BUTTONS and self.effects[b] == Effect.UNKNOWN:
        return b
    return None
