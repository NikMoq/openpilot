"""Universal PQ button layout: the short Caddy (ACC: RES +1, SET -1, UP/DOWN decades) and the Caddy Maxi
(GRA: UP/DOWN +-1, RES nothing, SET = current speed) both work; an unknown car learns which one it is."""
from opendbc.sunnypilot.car.volkswagen.pq_button_model import Effect, PQButtonModel
from opendbc.sunnypilot.car.volkswagen.pq_button_selection import select_pq_button


def test_default_layout_is_exactly_the_old_short_caddy_selection():
  m = PQButtonModel("VOLKSWAGEN_CADDY_10_20")
  for current in range(30, 140):
    for target in range(30, 140):
      assert m.select(target, current, "kph") == select_pq_button(target, current, "kph"), (target, current)
  assert m.select(80, 70, "mph") is None and m.select(80, 80, "kph") is None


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
