"""Held cruise presses (UP_HOLD / DOWN_HOLD): one layout for every PQ car, learned from the car's answers.

The Maxi (GRA wheel buttons) jumps to the next decade on a held UP (road logs 21.12.2026: 100 -> 101 -> 110 within
0.57 s); the short Caddy ACC stalk has its own decade move and is never held. Held presses exist only with Panda
firmware that reports ICBM status version 2."""
from opendbc.sunnypilot.car.volkswagen.pq_button_echo import EchoState, PQButtonEchoObserver
from opendbc.sunnypilot.car.volkswagen.pq_button_model import (BUTTON_ID, Effect, PQButtonModel, hold_landing, hold_s,
                                                                hold_ten_ms)
from opendbc.sunnypilot.car.volkswagen.pq_button_selection import select_pq_button
from opendbc.sunnypilot.car.volkswagen.pq_button_transaction import NativeRelease, PQButtonTransaction, StockFeedback

MAXI = "VOLKSWAGEN_CADDY_MAXI_10_20_CNG"


def model(fingerprint, hold=True):
  m = PQButtonModel(fingerprint)
  m.hold_supported = hold
  return m


def test_hold_encoding_matches_the_panda_command():
  assert BUTTON_ID["UP_HOLD"] == BUTTON_ID["UP"] == 1 and BUTTON_ID["DOWN_HOLD"] == BUTTON_ID["DOWN"] == 2
  assert hold_ten_ms("UP_HOLD") == hold_ten_ms("DOWN_HOLD") == 70 and hold_s("UP_HOLD") == 0.7
  assert all(hold_ten_ms(b) == 0 and hold_s(b) == 0 for b in ("UP", "DOWN", "SET", "RES"))


def test_hold_landing_is_the_decade_after_one_step():
  assert hold_landing("UP_HOLD", 100) == 110 and hold_landing("UP_HOLD", 92) == 100     # both seen on the road
  assert hold_landing("UP_HOLD", 109) == 120 and hold_landing("UP_HOLD", 108) == 110
  assert hold_landing("DOWN_HOLD", 123) == 120 and hold_landing("DOWN_HOLD", 121) == 110
  assert hold_landing("DOWN_HOLD", 120) == 110


def test_old_firmware_never_holds_and_keeps_every_old_choice():
  for fp in (MAXI, "VOLKSWAGEN_CADDY_10_20", "SOME_OTHER_PQ"):
    m, old = model(fp, hold=False), PQButtonModel(fp)
    for current in range(30, 140):
      for target in range(30, 140):
        assert m.select(target, current, "kph") == old.select(target, current, "kph")
        assert m.select(target, current, "kph") not in ("UP_HOLD", "DOWN_HOLD")


def test_short_caddy_stalk_is_never_held():
  m = model("VOLKSWAGEN_CADDY_10_20")
  for current in range(30, 140):
    for target in range(30, 140):
      assert m.select(target, current, "kph") == select_pq_button(target, current, "kph"), (target, current)


def test_maxi_holds_toward_a_far_target_and_taps_near_it():
  m = model(MAXI)
  assert m.select(130, 100, "kph") == "UP_HOLD"       # unproven: lands 110, a decade of margin to 130
  assert m.select(115, 100, "kph") == "UP"            # unproven hold would need 120: fine steps instead
  assert m.select(80, 123, "kph") == "DOWN_HOLD"
  assert m.select(115, 123, "kph") == "DOWN"
  m.observe("UP_HOLD", 100, 110)                     # the car shows it: no margin any more
  assert m.effects["UP_HOLD"] == Effect.DECADE and "UP_HOLD" in m.verified
  assert m.select(110, 100, "kph") == "UP_HOLD" and m.select(109, 100, "kph") == "UP"
  assert m.select(119, 109, "kph") == "UP"            # 109 -> 110 -> 120 would pass 119


def test_maxi_hold_that_does_something_else_is_dropped():
  m = model(MAXI)
  m.observe("DOWN_HOLD", 123, 110)                   # lands a decade lower than expected (120)
  assert m.effects["DOWN_HOLD"] == Effect.OTHER
  assert m.select(80, 123, "kph") == "DOWN"
  m.observe("UP_HOLD", 100, 101)                     # ignores the hold: just one step
  assert m.effects["UP_HOLD"] == Effect.FINE and m.select(140, 100, "kph") == "UP"
  m.observe("UP", 100, 101)                           # short buttons still pick the layout
  assert m.effects["SET"] == Effect.OTHER and m.effects["UP_HOLD"] == Effect.FINE


def test_unknown_wheel_button_car_tries_the_hold_only_when_far():
  m = model("SOME_OTHER_PQ")
  m.observe("UP", 100, 101)                           # UP is a fine step: this is a wheel-button car
  m.observe("UP", 101, 102)
  assert m.effects["UP"] == Effect.FINE and m.effects["UP_HOLD"] == Effect.DECADE   # assumed from the Maxi layout
  m2 = model("SOME_OTHER_PQ")
  m2.observe("UP", 100, 101)
  m2.observe("RES", 101, 120)                         # fits no known layout: holds unknown
  assert m2.effects["UP_HOLD"] == Effect.UNKNOWN
  assert m2.select(110, 101, "kph") == "UP"           # near: never an untried hold
  assert m2.select(130, 101, "kph") == "UP_HOLD"      # far: try it once
  m2.observe("UP_HOLD", 101, 110)
  assert m2.effects["UP_HOLD"] == Effect.DECADE


def test_transaction_waits_for_the_hold_and_learns_its_landing():
  m = model(MAXI)
  tx = PQButtonTransaction(transaction_timeout_s=1.0, feedback_max_age_s=0.12, release_max_age_s=0.12, settle_s=0.08, model=m)
  t = 10.0
  press = tx.update(now=t, target=130, speed_unit="kph", ready=True, active=True, target_fresh=True,
                    feedback=StockFeedback(100, t, True), release=NativeRelease(True, t, True))
  assert press.button == "UP_HOLD" and abs(press.deadline - (t + 1.7)) < 1e-9
  speed, released = 100, None
  for i in range(1, 100):
    now = t + 0.02 * i
    if now >= t + 0.09:
      speed = 101
    if now >= t + 0.57:
      speed = 110
    if now >= t + 0.72:
      released = released or now
    rel = NativeRelease(True, now, True) if released else NativeRelease(False, now, True)
    tx.update(now=now, target=130, speed_unit="kph", ready=True, active=True, target_fresh=True,
              feedback=StockFeedback(speed, now, True), release=rel)
    if tx.pending is None:
      break
  assert tx.pending is None and tx.blocked_reason is None and now > t + 0.7   # completed after the hold, not at +1
  assert m.effects["UP_HOLD"] == Effect.DECADE and "UP_HOLD" in m.verified


def native(counter, buttons=0):
  value = counter << 20 | 1 << 8 | 1 << 15 | 1 << 18 | buttons
  value |= (value >> 8 ^ value >> 16 ^ value >> 24) & 255
  return value.to_bytes(4, "little")


def test_echo_owns_a_held_press_for_its_whole_hold():
  for button, bit in (("UP_HOLD", 1 << 11), ("DOWN_HOLD", 1 << 10)):
    obs = PQButtonEchoObserver(max_age=0.5)
    obs.arm(button, 0.0)
    t, counter = 0.0, 0
    obs.observe(t, 0x38A, native(counter), 0)
    for _ in range(23):                               # ~0.7 s of pressed frames at 30 ms
      counter = (counter + 1) & 15
      t += 0.03
      obs.observe(t, 0x38A, native(counter), 0)
      obs.observe(t + 0.001, 0x38A, native(counter, bit), 130)
    assert obs.state == EchoState.PRESSED, obs.reason
    counter = (counter + 1) & 15
    t += 0.03
    obs.observe(t, 0x38A, native(counter), 0)
    obs.observe(t + 0.001, 0x38A, native(counter), 130)
    assert obs.state == EchoState.RELEASED
    short = PQButtonEchoObserver(max_age=0.5)        # a short press keeps its old 0.5 s ownership
    short.arm("UP", 0.0)
    short.observe(0.0, 0x38A, native(0), 0)
    short.observe(0.6, 0x38A, native(1), 0)
    assert short.state == EchoState.INVALID and short.reason == "stale_record"
