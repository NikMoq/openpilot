"""Universal PQ button layout: the short Caddy (ACC: RES +1, UP/DOWN decades, SET unusable) and the Caddy Maxi
(GRA: UP/DOWN +-1, RES nothing, SET = current speed) both work; an unknown car learns which one it is."""
from opendbc.sunnypilot.car.volkswagen.pq_button_model import Effect, PQButtonModel
from opendbc.sunnypilot.car.volkswagen.pq_button_selection import select_pq_button


def short_caddy(button, setpoint):
  """What the short Caddy answered on the road (17-22.12.2026)."""
  return {"RES": setpoint + 1, "UP": (setpoint // 10 + 1) * 10, "DOWN": ((setpoint - 1) // 10) * 10}[button]


def test_short_caddy_reaches_every_target_without_set():
  m = PQButtonModel("VOLKSWAGEN_CADDY_10_20")
  for start in range(30, 146):
    for target in range(30, 146):
      setpoint, presses, lowest = start, 0, start
      while (button := m.select(target, setpoint, "kph")) is not None:
        assert button in ("RES", "UP", "DOWN"), (target, setpoint)
        before, setpoint = setpoint, short_caddy(button, setpoint)
        assert setpoint >= m.lowest_answer(button, before, target)
        m.observe(button, before, setpoint)
        presses, lowest = presses + 1, min(lowest, setpoint)
        assert setpoint <= max(before, target) and presses < 40, (start, target)   # up never passes the target
      assert setpoint == target or 0 < setpoint - target < 3, (start, target, setpoint)
      assert lowest >= min(start, target - 9)
  assert m.select(80, 70, "mph") is None and m.select(80, 80, "kph") is None


def test_increase_is_unchanged():
  m = PQButtonModel("VOLKSWAGEN_CADDY_10_20")
  for current in range(30, 140):
    for target in range(current, 140):
      assert m.select(target, current, "kph") == select_pq_button(target, current, "kph"), (target, current)


def test_camera_of_22_12_no_longer_stays_at_80():
  """Set 80, the camera asked for 75: SET took 52, was ruled out, and at every later camera the car stayed at 80."""
  m = PQButtonModel("VOLKSWAGEN_CADDY_10_20")
  setpoint, trace = 80, []
  while (button := m.select(75, setpoint, "kph")) is not None:
    trace.append((button, setpoint))
    before, setpoint = setpoint, short_caddy(button, setpoint)
    m.observe(button, before, setpoint)
  assert setpoint == 75 and trace == [("DOWN", 80)] + [("RES", v) for v in range(70, 75)]


def test_transaction_accepts_the_decade_below_the_target_and_nothing_lower():
  from opendbc.sunnypilot.car.volkswagen.pq_button_transaction import NativeRelease, PQButtonTransaction, StockFeedback

  def answer(setpoint):
    tx = PQButtonTransaction(transaction_timeout_s=1.0, feedback_max_age_s=0.12, release_max_age_s=0.12, settle_s=0.08,
                             model=PQButtonModel("VOLKSWAGEN_CADDY_10_20"))

    def step(t, speed):
      return tx.update(now=t, target=75, speed_unit="kph", ready=True, active=True, target_fresh=True,
                       feedback=StockFeedback(speed, t, True), release=NativeRelease(True, t, True))
    assert step(10.0, 80).button == "DOWN"
    answers = (step(10.0 + i * 0.02, setpoint) for i in range(1, 30))
    return tx, next((p for p in answers if p is not None), None)

  tx, press = answer(70)
  assert tx.blocked_reason is None and press is not None and press.button == "RES"
  tx, press = answer(60)
  assert tx.blocked_reason == "unexpected_feedback" and press is None


def test_maxi_steps_with_up_and_down_never_res_or_set():
  m = PQButtonModel("VOLKSWAGEN_CADDY_MAXI_10_20_CNG")
  assert m.select(123, 120, "kph") == "UP"        # 18.12.2026: behind a camera it pressed RES 727 times for nothing
  assert m.select(130, 120, "kph") == "UP"
  assert m.select(117, 120, "kph") == "DOWN"
  assert m.select(110, 120, "kph") == "DOWN"


def test_unknown_car_that_answers_like_the_maxi_learns_it_in_two_presses():
  m = PQButtonModel("SOME_OTHER_PQ")
  assert m.select(123, 120, "kph") == "RES"
  m.observe("RES", 120, None)
  assert m.select(123, 120, "kph") == "RES"        # one silent press is not proof yet
  m.observe("RES", 120, None)
  assert m.effects["RES"] == Effect.NONE
  assert m.select(123, 120, "kph") == "UP"         # the other known layout: UP is the fine step here
  m.observe("UP", 120, 121)
  assert m.effects["UP"] == Effect.FINE and m.select(117, 121, "kph") == "DOWN"


def test_learned_answers_override_the_starting_layout():
  m = PQButtonModel("VOLKSWAGEN_CADDY_MAXI_10_20_CNG")
  m.observe("UP", 120, 130)                         # this one jumps to the next ten after all
  assert m.effects["UP"] == Effect.DECADE
  assert m.select(125, 120, "kph") == "RES" or m.select(125, 120, "kph") is None   # never overshoot with UP
  m2 = PQButtonModel("VOLKSWAGEN_CADDY_10_20")
  m2.observe("SET", 120, 113)                       # SET took the current speed: not a step down
  assert m2.effects["SET"] == Effect.OTHER
  assert m2.select(119, 120, "kph") != "SET"


def test_a_step_onto_a_decade_keeps_the_decade_belief():
  m = PQButtonModel("VOLKSWAGEN_CADDY_10_20")
  m.observe("UP", 119, 120)
  assert m.effects["UP"] == Effect.DECADE
  m.observe("UP", 120, 130)
  assert m.effects["UP"] == Effect.DECADE


def test_transaction_teaches_the_model_on_a_silent_press():
  from opendbc.sunnypilot.car.volkswagen.pq_button_transaction import NativeRelease, PQButtonTransaction, StockFeedback
  m = PQButtonModel("SOME_OTHER_PQ")
  tx = PQButtonTransaction(transaction_timeout_s=1.0, feedback_max_age_s=0.12, release_max_age_s=0.12, settle_s=0.08, model=m)
  for attempt in range(2):
    t0 = 10.0 * (attempt + 1)
    press = tx.update(now=t0, target=123, speed_unit="kph", ready=True, active=True, target_fresh=True,
                      feedback=StockFeedback(120, t0, True), release=NativeRelease(True, t0, True))
    assert press is not None and press.button == "RES"
    t1 = t0 + 1.01                                  # no change before the deadline
    tx.update(now=t1, target=123, speed_unit="kph", ready=True, active=True, target_fresh=True,
              feedback=StockFeedback(120, t1, True), release=NativeRelease(True, t1, True))
    assert tx.blocked_reason == "deadline_elapsed"
    tx.clear_after_external_confirmation(now=t1 + 0.05, transport_idle_confirmed=True,
                                         feedback=StockFeedback(120, t1 + 0.05, True), release=NativeRelease(True, t1 + 0.05, True))
  assert m.effects["RES"] == Effect.NONE
  t = 40.0
  press = tx.update(now=t, target=123, speed_unit="kph", ready=True, active=True, target_fresh=True,
                    feedback=StockFeedback(120, t, True), release=NativeRelease(True, t, True))
  assert press is not None and press.button == "UP"
