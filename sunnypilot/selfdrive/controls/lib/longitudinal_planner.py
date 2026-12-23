"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""


from cereal import messaging, custom
from opendbc.car import structs
from openpilot.common.constants import CV
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX
from openpilot.selfdrive.controls.lib.curve_speed import CurveSpeed
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_alerts_helper import E2EAlertsHelper
from openpilot.sunnypilot.selfdrive.controls.lib.lead_launch import LeadLaunch
from openpilot.sunnypilot.selfdrive.controls.lib.model_speed import ModelSpeedControl
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.smart_cruise_control import SmartCruiseControl
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import LIMIT_MIN_ACC, SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver
from openpilot.sunnypilot.selfdrive.controls.lib.stop_behind import StopBehind
from openpilot.sunnypilot.selfdrive.controls.lib.stop_hold import StopHold
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP

LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource

CAMERA_BRAKE_MARGIN = 50.  # m before the camera to be at its speed already: the distance is updated once a second


class NoCurveSpeed:
  def reset(self):
    pass

  def update(self, model, roll) -> float:
    return 0.0


class LongitudinalPlannerSP:
  dt: float
  openpilot_longitudinal = False

  def __init__(self, CP: structs.CarParams, CP_SP: structs.CarParamsSP, mpc):
    self.events_sp = EventsSP()
    self.scc = SmartCruiseControl()
    self.resolver = SpeedLimitResolver()
    self.sla = SpeedLimitAssist(CP, CP_SP)
    self.source = LongitudinalPlanSource.cruise
    self.e2e_alerts_helper = E2EAlertsHelper()

    self.output_v_target = 0.
    self.output_a_target = 0.
    self.stop_hold = StopHold()
    self.stop_behind = StopBehind()
    self.lead_launch = LeadLaunch()
    self.openpilot_longitudinal = CP.openpilotLongitudinalControl
    self.camera = self.resolver.camera
    self.camera.maximum_driver_speed_mps = V_CRUISE_MAX * CV.KPH_TO_MS
    icbm = (CP_SP.intelligentCruiseButtonManagementAvailable and not CP_SP.pcmCruiseSpeed and
            not CP.openpilotLongitudinalControl)
    # camera slowdown goes through the cruise buttons with the stock ACC and straight to the planner with our longitudinal
    self.camera_compatible = icbm or (CP_SP.intelligentCruiseButtonManagementAvailable and
                                      CP.openpilotLongitudinalControl and not CP.pcmCruise)
    self.model_speed = ModelSpeedControl(icbm)

  def pull_up_allowed(self, sm: messaging.SubMaster, reset_state: bool) -> bool:
    return (not reset_state and sm['carControl'].longActive and not sm['controlsState'].forceDecel and
            sm.all_checks(['radarState', 'carStateSP']))

  # LongitudinalPlanner assigns this every frame: a release shorter than the debounce keeps the stop
  @property
  def output_should_stop(self) -> bool:
    return self.stop_hold.should_stop

  @output_should_stop.setter
  def output_should_stop(self, should_stop: bool) -> None:
    self.stop_hold.update(should_stop)

  def update_targets(self, sm: messaging.SubMaster, v_ego: float, a_ego: float, v_cruise: float) -> tuple[float, float]:
    CS = sm['carState']
    v_cruise_cluster_kph = min(CS.vCruiseCluster, V_CRUISE_MAX)
    v_cruise_cluster = v_cruise_cluster_kph * CV.KPH_TO_MS

    long_enabled = sm['carControl'].enabled
    long_override = sm['carControl'].cruiseControl.override

    # Smart Cruise Control
    self.scc.update(sm, long_enabled, long_override, v_ego, a_ego, v_cruise)

    # Speed the model wants, through the cruise buttons (the curve offset is the one of the previous frame)
    self.model_speed.update(sm, long_enabled, long_override, v_ego, a_ego, v_cruise,
                            curve_offset=getattr(self.curve_speed, 'accel_offset', 0.0))

    # Speed Limit Resolver
    self.resolver.update(v_ego, sm, camera_compatible=self.camera_compatible)

    # Speed Limit Assist
    has_speed_limit = self.resolver.speed_limit_valid or self.resolver.speed_limit_last_valid
    self.sla.update(long_enabled, long_override, v_ego, a_ego, v_cruise_cluster, self.resolver.speed_limit,
                    self.resolver.speed_limit_final_last, has_speed_limit, self.resolver.distance, self.events_sp,
                    camera_mode=self.resolver.camera_mode, camera_event_id=self.camera.output.event_id,
                    camera_auto_confirm=self.camera.output.automatic and CS.cruiseState.enabled)

    targets = {
      LongitudinalPlanSource.cruise: (v_cruise, a_ego),
      LongitudinalPlanSource.sccVision: (self.scc.vision.output_v_target, self.scc.vision.output_a_target),
      LongitudinalPlanSource.sccMap: (self.scc.map.output_v_target, self.scc.map.output_a_target),
      LongitudinalPlanSource.speedLimitAssist: (self.sla.output_v_target, self.sla.output_a_target),
      LongitudinalPlanSource.modelSpeed: (self.model_speed.output_v_target, self.model_speed.output_a_target),
    }

    self.source = min(targets, key=lambda k: targets[k][0])
    self.output_v_target, self.output_a_target = targets[self.source]
    self.camera.set_automatic_target(self.output_v_target)

    return self.output_v_target, self.output_a_target

  def camera_accel_min(self, v_ego: float, a_min: float) -> float:
    """Braking limit of the cruise law: with our longitudinal, enough to be at the camera's speed before the camera."""
    if not (self.openpilot_longitudinal and self.source == LongitudinalPlanSource.speedLimitAssist and
            self.camera.output.automatic and self.camera.output.countdown_valid):
      return a_min
    distance = max(self.resolver.distance - CAMERA_BRAKE_MARGIN, 1.)
    accel = (self.output_v_target ** 2 - v_ego ** 2) / (2. * distance)
    return min(a_min, max(accel, LIMIT_MIN_ACC))

  def _update_curve_speed(self) -> None:
    # with Smart Cruise Control vision on, curve slowdown is its job, not the planner's e2e curve offset
    scc_curves = self.scc.vision.enabled and self.openpilot_longitudinal
    if scc_curves != isinstance(self.curve_speed, NoCurveSpeed):
      self.curve_speed = NoCurveSpeed() if scc_curves else CurveSpeed(self.dt)

  def update(self, sm: messaging.SubMaster) -> None:
    self._update_curve_speed()
    self.events_sp.clear()
    self.e2e_alerts_helper.update(sm, self.events_sp)

  def publish_longitudinal_plan_sp(self, sm: messaging.SubMaster, pm: messaging.PubMaster) -> None:
    plan_sp_send = messaging.new_message('longitudinalPlanSP')

    plan_sp_send.valid = sm.all_checks(service_list=['carState', 'controlsState'])

    longitudinalPlanSP = plan_sp_send.longitudinalPlanSP
    longitudinalPlanSP.longitudinalPlanSource = self.source
    longitudinalPlanSP.vTarget = float(self.output_v_target)
    longitudinalPlanSP.aTarget = float(self.output_a_target)
    longitudinalPlanSP.events = self.events_sp.to_msg()
    camera_control = longitudinalPlanSP.speedCameraControl
    camera_control.enabled = self.resolver.camera_mode
    camera_control.active = self.camera.output.automatic
    camera_control.speedCap = self.resolver.speed_limit_final if self.camera.output.automatic else 0.0
    camera_control.state = {"IDLE": "inactive", "APPROACHING": "approaching", "ACTIVE": "active",
                            "DRIVER_OVERRIDE": "driverOverride", "PASSED": "passed"}[self.camera.output.state]
    camera_control.reason = self.camera.output.reason
    if self.resolver.camera_target_below_minimum and not self.openpilot_longitudinal:
      camera_control.reason += ":below_stock_acc_minimum"
    camera_control.manualTakeover = self.camera.output.manual
    camera_control.driverSetSpeed = sm['carState'].vCruise * CV.KPH_TO_MS
    camera_control.eventId = self.camera.output.event_id
    camera_control.distance = self.camera.output.distance
    camera_control.countdownValid = self.camera.output.countdown_valid
    camera_control.reactionDistance = self.resolver.camera_reaction_distance
    camera_control.rawLimit = self.resolver.camera_display_raw_limit
    camera_control.appliedOffset = self.resolver.camera_display_offset

    # Smart Cruise Control
    smartCruiseControl = longitudinalPlanSP.smartCruiseControl
    # Vision Control
    sccVision = smartCruiseControl.vision
    sccVision.state = self.scc.vision.state
    sccVision.vTarget = float(self.scc.vision.output_v_target)
    sccVision.aTarget = float(self.scc.vision.output_a_target)
    sccVision.currentLateralAccel = float(self.scc.vision.current_lat_acc)
    sccVision.maxPredictedLateralAccel = float(self.scc.vision.max_pred_lat_acc)
    sccVision.enabled = self.scc.vision.is_enabled
    sccVision.active = self.scc.vision.is_active
    # Map Control
    sccMap = smartCruiseControl.map
    sccMap.state = self.scc.map.state
    sccMap.vTarget = float(self.scc.map.output_v_target)
    sccMap.aTarget = float(self.scc.map.output_a_target)
    sccMap.enabled = self.scc.map.is_enabled
    sccMap.active = self.scc.map.is_active

    # Speed Limit
    speedLimit = longitudinalPlanSP.speedLimit
    resolver = speedLimit.resolver
    resolver.speedLimit = float(self.resolver.speed_limit)
    resolver.speedLimitLast = float(self.resolver.speed_limit_last)
    resolver.speedLimitFinal = float(self.resolver.speed_limit_final)
    resolver.speedLimitFinalLast = float(self.resolver.speed_limit_final_last)
    resolver.speedLimitValid = self.resolver.speed_limit_valid
    resolver.speedLimitLastValid = self.resolver.speed_limit_last_valid
    resolver.speedLimitOffset = float(self.resolver.speed_limit_offset)
    resolver.distToSpeedLimit = float(self.resolver.distance)
    resolver.source = self.resolver.source
    assist = speedLimit.assist
    assist.state = self.sla.state
    assist.enabled = self.sla.is_enabled
    assist.active = self.sla.is_active
    assist.vTarget = float(self.sla.output_v_target)
    assist.aTarget = float(self.sla.output_a_target)

    # E2E Alerts
    e2eAlerts = longitudinalPlanSP.e2eAlerts
    e2eAlerts.greenLightAlert = self.e2e_alerts_helper.green_light_alert
    e2eAlerts.leadDepartAlert = self.e2e_alerts_helper.lead_depart_alert

    pm.send('longitudinalPlanSP', plan_sp_send)
