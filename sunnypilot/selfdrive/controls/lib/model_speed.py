"""
Autospeed of openpilot 1.0 for cars whose stock ACC drives: the speed the model wants, as one more ICBM target.

With openpilot longitudinal the 1.0 planner takes the lowest of radar, cruise and model accelerations. Here gas and
brake belong to the stock ACC, so the model acceleration becomes a set speed for ICBM:
- the ceiling is always the speed the driver has set, this only lowers it;
- a car ahead is the job of the stock ACC: behind one the limit is never lowered (the model slows down for it too);
- the set speed moves in 5 km/h steps, so that cruise buttons are not pressed all the time;
- the stock ACC does not go below 30 km/h: this does NOT stop the car at a red light.
"""
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET
from openpilot.sunnypilot import PARAMS_UPDATE_PERIOD

PARAM = "ModelSpeedControl"

HORIZON = 5.0            # s, set speed = current speed + model acceleration over this time
ACCEL_FILTER_TS = 0.5    # s
MIN_KPH = 30.0           # lowest stock ACC set speed
STEP_KPH = 5.0
SLOWDOWN_ACCEL = -0.2    # m/s^2, the limit is only lowered while the model really slows down ...
SLOWDOWN_MARGIN_KPH = 5.0  # ... to this much below the current limit ...
ENTER_TIME = 0.8         # ... for this long; once limiting, further steps down come sooner
LOWER_TIME = 0.3
EXIT_MARGIN_KPH = 2.0
RAISE_TIME = 1.5         # the model has to want more for this long before the limit goes up
LEAD_TIME_GAP = 3.5      # s
LEAD_MIN_DISTANCE = 25.0  # m


class ModelSpeedControl:
  def __init__(self, available: bool, dt: float = DT_MDL):
    self.available = available
    self.dt = dt
    self.params = Params()
    self.frame = -1
    self.enabled = self._read_param()
    self.accel = FirstOrderFilter(0.0, ACCEL_FILTER_TS, dt, initialized=False)
    self.output_v_target = V_CRUISE_UNSET
    self.output_a_target = 0.0
    self.reset()

  def _read_param(self) -> bool:
    return self.available and self.params.get_bool(PARAM)

  def reset(self) -> None:
    self.limit_kph: float | None = None
    self.lower_t = 0.0
    self.raise_t = 0.0
    self.accel.initialized = False
    self.output_v_target = V_CRUISE_UNSET

  @property
  def is_active(self) -> bool:
    return self.limit_kph is not None

  @staticmethod
  def follows_lead(sm, v_ego: float) -> bool:
    lead = sm['radarState'].leadOne
    return bool(lead.status and lead.dRel < max(LEAD_MIN_DISTANCE, v_ego * LEAD_TIME_GAP))

  def update(self, sm, long_enabled: bool, long_override: bool, v_ego: float, a_ego: float, v_cruise: float,
             curve_offset: float = 0.0) -> None:
    self.frame += 1
    if self.frame % int(PARAMS_UPDATE_PERIOD / self.dt) == 0:
      self.enabled = self._read_param()
    self.output_a_target = a_ego

    if not self.enabled or not long_enabled or long_override or v_cruise <= 0.0:
      self.reset()
      return

    accel = self.accel.update(float(sm['modelV2'].action.desiredAcceleration) + curve_offset)
    wanted_kph = max((v_ego + accel * HORIZON) * CV.MS_TO_KPH, MIN_KPH)
    ceiling_kph = v_cruise * CV.MS_TO_KPH
    current_kph = ceiling_kph if self.limit_kph is None else min(self.limit_kph, ceiling_kph)
    step_kph = max(STEP_KPH * (wanted_kph // STEP_KPH), MIN_KPH)

    release = wanted_kph >= ceiling_kph - EXIT_MARGIN_KPH

    lower = (accel <= SLOWDOWN_ACCEL and step_kph < current_kph and wanted_kph <= current_kph - SLOWDOWN_MARGIN_KPH and
             not self.follows_lead(sm, v_ego))
    self.lower_t = self.lower_t + self.dt if lower else 0.0
    higher = self.limit_kph is not None and accel > 0.0 and (step_kph > current_kph or release)
    self.raise_t = self.raise_t + self.dt if higher else 0.0

    if self.lower_t >= (ENTER_TIME if self.limit_kph is None else LOWER_TIME):
      self.limit_kph = step_kph
      self.lower_t = 0.0
    elif self.raise_t >= RAISE_TIME:
      self.limit_kph = None if release else step_kph
      self.raise_t = 0.0

    if self.limit_kph is not None and self.limit_kph >= ceiling_kph:
      self.limit_kph = None
    self.output_v_target = V_CRUISE_UNSET if self.limit_kph is None else self.limit_kph * CV.KPH_TO_MS
