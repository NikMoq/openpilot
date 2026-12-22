/**
 * Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.
 *
 * This file is part of sunnypilot and is licensed under the MIT License.
 * See the LICENSE.md file in the root directory for more details.
 */
#include <QPainterPath>

#include "selfdrive/ui/sunnypilot/qt/onroad/hud.h"

#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/sunnypilot/qt/onroad/camera_warning.h"



HudRendererSP::HudRendererSP() {
  plus_arrow_up_img = loadPixmap("../../sunnypilot/selfdrive/assets/img_plus_arrow_up", {90, 90});
  minus_arrow_down_img = loadPixmap("../../sunnypilot/selfdrive/assets/img_minus_arrow_down", {90, 90});

  int size = e2e_alert_size * 2 - 40;
  green_light_alert_img = loadPixmap("../../sunnypilot/selfdrive/assets/images/green_light.png", {size, size});
  lead_depart_alert_img = loadPixmap("../../sunnypilot/selfdrive/assets/images/lead_depart.png", {size, size});
}

void HudRendererSP::updateState(const UIState &s) {
  HudRenderer::updateState(s);

  float speedConv = is_metric ? MS_TO_KPH : MS_TO_MPH;
  devUiInfo = s.scene.dev_ui_info;
  roadName = s.scene.road_name;
  showTurnSignals = s.scene.turn_signals;
  speedLimitMode = static_cast<SpeedLimitMode>(s.scene.speed_limit_mode);
  speedUnit = is_metric ? tr("km/h") : tr("mph");
  speedCameraEnabled = params.get("SpeedCameraEnabled").empty() || params.getBool("SpeedCameraEnabled");
  speedCameraAlertDistance = cameraReactionDistance();
  standstillTimer = s.scene.standstill_timer;

  const SubMaster &sm = *(s.sm);
  const auto cs = sm["controlsState"].getControlsState();
  const auto car_state = sm["carState"].getCarState();
  const auto car_control = sm["carControl"].getCarControl();
  const auto radar_state = sm["radarState"].getRadarState();
  const auto is_gps_location_external = sm.rcv_frame("gpsLocationExternal") > 1;
  const char *gps_source = is_gps_location_external ? "gpsLocationExternal" : "gpsLocation";
  const auto gpsLocation = is_gps_location_external ? sm[gps_source].getGpsLocationExternal() : sm[gps_source].getGpsLocation();
  const auto ltp = sm["liveTorqueParameters"].getLiveTorqueParameters();
  const auto car_params = sm["carParams"].getCarParams();
  const auto car_params_sp = sm["carParamsSP"].getCarParamsSP();
  const auto lp_sp = sm["longitudinalPlanSP"].getLongitudinalPlanSP();
  const auto lmd = sm["liveMapDataSP"].getLiveMapDataSP();

  if (sm.updated("carParams")) {
    steerControlType = car_params.getSteerControlType();
  }

  if (sm.updated("carParamsSP")) {
    pcmCruiseSpeed = car_params_sp.getPcmCruiseSpeed();
  }

  if (sm.updated("longitudinalPlanSP")) {
    speedLimit = lp_sp.getSpeedLimit().getResolver().getSpeedLimit() * speedConv;
    speedLimitLast = lp_sp.getSpeedLimit().getResolver().getSpeedLimitLast() * speedConv;
    speedLimitOffset = lp_sp.getSpeedLimit().getResolver().getSpeedLimitOffset() * speedConv;
    speedLimitValid = lp_sp.getSpeedLimit().getResolver().getSpeedLimitValid();
    speedLimitLastValid = lp_sp.getSpeedLimit().getResolver().getSpeedLimitLastValid();
    speedLimitFinalLast = lp_sp.getSpeedLimit().getResolver().getSpeedLimitFinalLast() * speedConv;
    speedLimitSource = lp_sp.getSpeedLimit().getResolver().getSource();
    speedLimitAssistState = lp_sp.getSpeedLimit().getAssist().getState();
    speedLimitAssistActive = lp_sp.getSpeedLimit().getAssist().getActive();
    smartCruiseControlVisionEnabled = lp_sp.getSmartCruiseControl().getVision().getEnabled();
    smartCruiseControlVisionActive = lp_sp.getSmartCruiseControl().getVision().getActive();
    smartCruiseControlMapEnabled = lp_sp.getSmartCruiseControl().getMap().getEnabled();
    smartCruiseControlMapActive = lp_sp.getSmartCruiseControl().getMap().getActive();
    modelSpeedActive = lp_sp.getLongitudinalPlanSource() == cereal::LongitudinalPlanSP::LongitudinalPlanSource::MODEL_SPEED;
    const auto camera_control = lp_sp.getSpeedCameraControl();
    speedCameraControlEnabled = camera_control.getEnabled();
    speedCameraControlActive = camera_control.getActive();
    speedCameraControlSpeedCapMps = camera_control.getSpeedCap();
    speedCameraControlState = QString::fromStdString(camera_control.getState());
    speedCameraControlReason = QString::fromStdString(camera_control.getReason());
    speedCameraControlManualTakeover = camera_control.getManualTakeover();
  }
  if (!sm.alive("longitudinalPlanSP") || !sm.valid("longitudinalPlanSP")) {
    // These are display-only fields. Hide an unknown control state rather than
    // showing a stale target or asserting that vehicle control has disengaged.
    speedCameraControlEnabled = false;
    speedCameraControlActive = false;
    speedCameraControlSpeedCapMps = 0.0f;
    speedCameraControlState.clear();
    speedCameraControlReason.clear();
    speedCameraControlManualTakeover = false;
    modelSpeedActive = false;
  }
  navBanner.update(sm, is_metric);
  greenLightAlert = lp_sp.getE2eAlerts().getGreenLightAlert();
  leadDepartAlert = lp_sp.getE2eAlerts().getLeadDepartAlert();

  if (sm.updated("liveMapDataSP")) {
    roadNameStr = QString::fromStdString(lmd.getRoadName());
    speedLimitAheadValid = lmd.getSpeedLimitAheadValid();
    speedLimitAhead = lmd.getSpeedLimitAhead() * speedConv;
    speedLimitAheadDistance = lmd.getSpeedLimitAheadDistance();
    speedCameraAheadValid = lmd.getSpeedCameraAheadValid();
    speedCameraAheadDistance = lmd.getSpeedCameraAheadDistance();
    speedCameraSpeedLimit = lmd.getSpeedCameraSpeedLimit() * speedConv;
    speedCameraType = QString::fromStdString(lmd.getSpeedCameraType());
    if (speedLimitAheadDistance < speedLimitAheadDistancePrev && speedLimitAheadValidFrame < SPEED_LIMIT_AHEAD_VALID_FRAME_THRESHOLD) {
      speedLimitAheadValidFrame++;
    } else if (speedLimitAheadDistance > speedLimitAheadDistancePrev && speedLimitAheadValidFrame > 0) {
      speedLimitAheadValidFrame--;
    }
  }
  speedLimitAheadDistancePrev = speedLimitAheadDistance;
  if (!sm.alive("liveMapDataSP") || !sm.valid("liveMapDataSP")) {
    speedCameraAheadValid = false;
  }

  const bool fresh_plan = sm.alive("longitudinalPlanSP") && sm.valid("longitudinalPlanSP") &&
                          nanos_since_boot() - sm.rcv_time("longitudinalPlanSP") < 2500000000ULL;
  const bool requested_camera = params.getBool("SpeedCameraControlEnabled");
  // Keep the native sign shell visible while the requested source starts or has no camera.
  const bool effective_camera = requested_camera;
  updateCameraPresentation(lp_sp.getSpeedCameraControl(), effective_camera,
                           fresh_plan, speedConv);
  const bool fresh_cruise = sm.alive("carState") && sm.valid("carState") &&
                            nanos_since_boot() - sm.rcv_time("carState") < 2500000000ULL;
  updateCameraCruisePresentation(lp_sp, fresh_plan && fresh_cruise, speedConv, car_state.getVCruise());

  // liveMapDataSP has coordinates/type but no stable camera ID. No camera
  // identity is latched: each fresh selection must meet the user's distance.
  // The sole retained bit permits an explicit position-lost notice after a
  // visible warning; it never retains a limit/distance or opens a new warning.
  const bool fresh_map = sm.alive("liveMapDataSP") && nanos_since_boot() - sm.rcv_time("liveMapDataSP") < 2500000000ULL;
  updateCameraWarningPresentation(lmd, fresh_map, sm.valid("liveMapDataSP"));
  updateCameraDiagnosticText(nanos_since_boot() * 1e-9);

  static int reverse_delay = 0;
  bool reverse_allowed = false;
  if (car_state.getGearShifter() != cereal::CarState::GearShifter::REVERSE) {
    reverse_delay = 0;
    reverse_allowed = false;
  } else {
    reverse_delay += 50;
    if (reverse_delay >= 1000) {
      reverse_allowed = true;
    }
  }

  reversing = reverse_allowed;

  if (sm.updated("liveParameters")) {
    roll = sm["liveParameters"].getLiveParameters().getRoll();
  }

  if (sm.updated("deviceState")) {
    memoryUsagePercent = sm["deviceState"].getDeviceState().getMemoryUsagePercent();
  }

  if (sm.updated(gps_source)) {
    gpsAccuracy = is_gps_location_external ? gpsLocation.getHorizontalAccuracy() : 1.0;  // External reports accuracy, internal does not.
    altitude = gpsLocation.getAltitude();
    bearingAccuracyDeg = gpsLocation.getBearingAccuracyDeg();
    bearingDeg = gpsLocation.getBearingDeg();
  }

  if (sm.updated("liveTorqueParameters")) {
    torquedUseParams = ltp.getUseParams();
    latAccelFactorFiltered = ltp.getLatAccelFactorFiltered();
    frictionCoefficientFiltered = ltp.getFrictionCoefficientFiltered();
    liveValid = ltp.getLiveValid();
  }

  latActive = car_control.getLatActive();
  actuators = car_control.getActuators();
  longOverride = car_control.getCruiseControl().getOverride();
  carControlEnabled = car_control.getEnabled();

  steerOverride = car_state.getSteeringPressed();
  lead_d_rel = radar_state.getLeadOne().getDRel();
  lead_v_rel = radar_state.getLeadOne().getVRel();
  lead_status = radar_state.getLeadOne().getStatus();
  torqueLateral = steerControlType == cereal::CarParams::SteerControlType::TORQUE;
  angleSteers = car_state.getSteeringAngleDeg();
  desiredCurvature = cs.getDesiredCurvature();
  curvature = cs.getCurvature();
  vEgo = car_state.getVEgo();
  aEgo = car_state.getAEgo();
  steeringTorqueEps = car_state.getSteeringTorqueEps();
  hudBars.update(latActive ? actuators.getTorque() : 0.0f, aEgo, latActive);

  isStandstill = car_state.getStandstill();
  if (!s.scene.started) standstillElapsedTime = 0.0;

  // override stock current speed values
  float v_ego = (v_ego_cluster_seen && !s.scene.trueVEgoUI) ? car_state.getVEgoCluster() : car_state.getVEgo();
  speed = std::max<float>(0.0f, v_ego * (is_metric ? MS_TO_KPH : MS_TO_MPH));
  hideVEgoUI = s.scene.hideVEgoUI;

  leftBlinkerOn = car_state.getLeftBlinker();
  rightBlinkerOn = car_state.getRightBlinker();
  leftBlindspot = car_state.getLeftBlindspot();
  rightBlindspot = car_state.getRightBlindspot();

  speedCluster = car_state.getCruiseState().getSpeedCluster() * speedConv;

  allow_e2e_alerts = sm["selfdriveState"].getSelfdriveState().getAlertSize() == cereal::SelfdriveState::AlertSize::NONE &&
                     sm.rcv_frame("driverStateV2") > s.scene.started_frame && !reversing;
}

void HudRendererSP::draw(QPainter &p, const QRect &surface_rect) {
  HudRenderer::draw(p, surface_rect);

  e2eAlertDisplayTimer = std::max(0, e2eAlertDisplayTimer - 1);

  p.save();

  cameraLayoutActive = !cameraMode && !cameraAwaitRoadPlan && !reversing && (cameraWarningVisible || cameraPositionLost);
  if (is_cruise_available || cameraLayoutActive) {
    drawSetSpeedSP(p, surface_rect);
  }

  if (!hideVEgoUI) {
    drawCurrentSpeedSP(p, surface_rect);
  }

  if (!reversing) {
    // Smart Cruise Control
    int x_offset = -260;
    int y1_offset = -80;
    int y2_offset = -140;

    int y_scc_v = 0, y_scc_m = 0;
    const int orders[2] = {y1_offset, y2_offset};
    int i = 0;
    // SCC-V takes first order
    if (smartCruiseControlVisionEnabled) y_scc_v = orders[i++];
    if (smartCruiseControlMapEnabled) y_scc_m = orders[i++];

    // Smart Cruise Control - Vision
    bool scc_vision_active_pulse = pulseElement(smartCruiseControlVisionFrame);
    if ((smartCruiseControlVisionEnabled && !smartCruiseControlVisionActive) || (smartCruiseControlVisionActive && scc_vision_active_pulse)) {
      drawSmartCruiseControlOnroadIcon(p, surface_rect, x_offset, y_scc_v, "SCC-V");
    }
    smartCruiseControlVisionFrame = smartCruiseControlVisionActive ? (smartCruiseControlVisionFrame + 1) : 0;

    // Smart Cruise Control - Map
    bool scc_map_active_pulse = pulseElement(smartCruiseControlMapFrame);
    if ((smartCruiseControlMapEnabled && !smartCruiseControlMapActive) || (smartCruiseControlMapActive && scc_map_active_pulse)) {
      drawSmartCruiseControlOnroadIcon(p, surface_rect, x_offset, y_scc_m, "SCC-M");
    }
    smartCruiseControlMapFrame = smartCruiseControlMapActive ? (smartCruiseControlMapFrame + 1) : 0;

    // The set speed is lowered because the model wants to go slower
    if (modelSpeedActive && pulseElement(modelSpeedFrame)) {
      drawSmartCruiseControlOnroadIcon(p, surface_rect, x_offset, i == 0 ? y1_offset : i == 1 ? y2_offset : -200, tr("AUTO").toStdString());
    }
    modelSpeedFrame = modelSpeedActive ? (modelSpeedFrame + 1) : 0;

    navBanner.draw(p, surface_rect);
    hudBars.draw(p, surface_rect, devUiInfo == 2 ? 60 : 0);

    // Bottom Dev UI
    if (devUiInfo == 2) {
      QRect rect_bottom(surface_rect.left(), surface_rect.bottom() - 60, surface_rect.width(), 61);
      p.setPen(Qt::NoPen);
      p.setBrush(QColor(0, 0, 0, 100));
      p.drawRect(rect_bottom);
      drawBottomDevUI(p, rect_bottom.left(), rect_bottom.center().y());
    }

    // Right Dev UI
    if (devUiInfo != 0) {
      QRect rect_right(surface_rect.right() - (UI_BORDER_SIZE * 2), UI_BORDER_SIZE * 1.5, 184, 170);
      drawRightDevUI(p, surface_rect.right() - 184 - UI_BORDER_SIZE * 2, UI_BORDER_SIZE * 2 + rect_right.height());
    }

    // Speed Limit
    bool showSpeedLimit;
    bool speed_limit_assist_pre_active_pulse = pulseElement(speedLimitAssistFrame);

    // Position speed limit sign next to set speed box
    const int sign_width = is_metric ? 200 : 172;
    const int sign_x = is_metric ? 280 : 272;
    const int sign_y = 45;
    const int sign_height = 204;
    QRect sign_rect(sign_x, sign_y, sign_width, sign_height);

    if (!cameraMode && !cameraAwaitRoadPlan && speedLimitMode != SpeedLimitMode::OFF &&
        speedLimitAssistState == cereal::LongitudinalPlanSP::SpeedLimit::AssistState::PRE_ACTIVE) {
      speedLimitAssistFrame++;
      showSpeedLimit = speed_limit_assist_pre_active_pulse;
      drawSpeedLimitPreActiveArrow(p, sign_rect);
    } else {
      speedLimitAssistFrame = 0;
      showSpeedLimit = speedLimitSignVisible();
    }

    if (showSpeedLimit) {
      if (cameraLayoutActive) {
        const QRect card = cameraOverlayRect(surface_rect);
        const bool has_limit = speedLimitValid || speedLimitLastValid;
        const bool overspeed = has_limit && std::nearbyint(speedLimitFinalLast) < std::nearbyint(speed);
        const QColor color = speedLimitMode >= SpeedLimitMode::WARNING && overspeed ? QColor(255, 80, 80)
                            : !speedLimitValid && speedLimitLastValid ? QColor(145, 155, 149) : QColor(Qt::white);
        cameraOutlinedText(p, QRect(card.left() + 352, card.top() + 14, 304, 44), tr("LIMIT"), 32, QColor(185, 195, 203));
        cameraOutlinedText(p, QRect(card.left() + 352, card.top() + 62, 200, 112),
                           has_limit && std::isfinite(speedLimitLast) ? QString::number(std::nearbyint(speedLimitLast)) : "\u2014", 90, color);
        if (has_limit && std::isfinite(speedLimitOffset) && speedLimitOffset != 0) {
          cameraOutlinedText(p, QRect(card.left() + 552, card.top() + 90, 104, 60),
                             (speedLimitOffset > 0 ? "+" : "") + QString::number(std::nearbyint(speedLimitOffset)), 32, color);
        }
      } else {
        drawSpeedLimitSigns(p, sign_rect);
      }
    }
    // During a camera event the upcoming sign has its own space and stays
    // visible while the current road limit pulses for assist confirmation.
    if (!cameraMode && !cameraAwaitRoadPlan && ((cameraLayoutActive && speedLimitMode != SpeedLimitMode::OFF) ||
        (showSpeedLimit && speedLimitAssistState != cereal::LongitudinalPlanSP::SpeedLimit::AssistState::PRE_ACTIVE))) {
      drawUpcomingSpeedLimit(p, surface_rect);
    }

    if (!cameraMode && !cameraAwaitRoadPlan) drawSpeedCameraWarning(p, surface_rect);

    drawCameraStatus(p, sign_rect);

    // Road Name
    drawRoadName(p, surface_rect);

    // Green Light & Lead Depart Alerts
    if (greenLightAlert || leadDepartAlert) {
      e2eAlertDisplayTimer = 3 * UI_FREQ;
      // reset onroad sleep timer for e2e alerts
      uiStateSP()->reset_onroad_sleep_timer();
    }

    if (e2eAlertDisplayTimer > 0) {
      e2eAlertFrame++;
      if (greenLightAlert) {
        alert_text = tr("GREEN\nLIGHT");
        alert_img = green_light_alert_img;
      }
      else if (leadDepartAlert) {
        alert_text = tr("LEAD VEHICLE\nDEPARTING");
        alert_img = lead_depart_alert_img;
      }
      drawE2eAlert(p, surface_rect);
    }
    // Standstill Timer
    else if (standstillTimer && isStandstill) {
      alert_img = QPixmap();

      standstillElapsedTime += 1.0 / UI_FREQ;
      int minute = static_cast<int>(standstillElapsedTime / 60);
      int second = static_cast<int>(standstillElapsedTime - (minute * 60));
      alert_text = QString("%1:%2").arg(minute, 1, 10, QChar('0')).arg(second, 2, 10, QChar('0'));
      drawE2eAlert(p, surface_rect, tr("STOPPED"));
      e2eAlertFrame++;
    }
    // No Alerts displayed
    else {
      e2eAlertFrame = 0;
      if (!isStandstill) standstillElapsedTime = 0.0;
    }

    // Blinker
    if (showTurnSignals) {
      drawBlinker(p, surface_rect);
    }
  }

  p.restore();
}

void HudRendererSP::drawSpeedCameraWarning(QPainter &p, const QRect &surface_rect) {
  CameraControlOverlay control{
    speedCameraControlEnabled,
    speedCameraControlActive,
    speedCameraControlSpeedCapMps,
    speedCameraControlState,
    speedCameraControlReason,
    speedCameraControlManualTakeover,
  };
  drawCameraOverlay(p, surface_rect, cameraWarningVisible,
                    speedCameraAheadDistance, speedCameraSpeedLimit, is_metric, control, cameraPositionLost);
}

void HudRendererSP::updateCameraWarningPresentation(cereal::LiveMapDataSP::Reader map,
                                                    bool fresh, bool valid) {
  const QString reason = QString::fromStdString(map.getSpeedCameraControlReason());
  cameraGpsWeak = fresh && reason == "gps_unreliable";
  if (fresh && valid && reason == "odometry_passed") {
    cameraWarningVisible = cameraPositionLost = false;
    return;
  }
  const double distance = map.getSpeedCameraAheadDistance();
  // Only the producer's explicitly retained identity may use speed-integrated
  // distance without GPS. This renderer never integrates or selects a camera.
  const bool odometry_warning = fresh && valid && reason == "odometry_tracking" &&
                                map.getSpeedCameraAheadValid() && map.getSpeedCameraEventId().size() > 0 &&
                                std::isfinite(distance) && distance >= 0;
  const bool location_ready = map.getLocationValid() || odometry_warning;
  const bool position_lost = fresh && !location_ready;
  const bool fresh_warning = fresh && valid && location_ready && map.getSpeedCameraAheadValid() &&
                             std::isfinite(distance) && distance >= 0 && distance <= speedCameraAlertDistance;
  cameraPositionLost = speedCameraEnabled && position_lost && (cameraWarningVisible || cameraPositionLost);
  cameraWarningVisible = speedCameraEnabled && fresh_warning;
}

int HudRendererSP::cameraReactionDistance() {
  return camera_ui::reactionDistance(QString::fromStdString(params.get("SpeedCameraReactionDistance")).toInt());
}

void HudRendererSP::updateCameraPresentation(cereal::LongitudinalPlanSP::SpeedCameraControl::Reader camera,
                                             bool camera_mode, bool fresh, float conversion) {
  if (!camera_mode) {
    cameraAwaitRoadPlan |= cameraMode;
    cameraMode = false;
    if (fresh && !camera.getEnabled()) cameraAwaitRoadPlan = false;
    if (cameraAwaitRoadPlan) {
      speedLimit = speedLimitLast = speedLimitOffset = speedLimitFinalLast = 0;
      speedLimitValid = speedLimitLastValid = false;
    }
    cameraRemaining.reset();
    cameraCountdown.clear();
    cameraEventId.clear();
    cameraSignVisible = false;
    return;
  }
  cameraMode = true;
  cameraPlanFresh = fresh;
  cameraAwaitRoadPlan = false;
  cameraEventId = camera.getEventId();
  speedCameraControlState = QString::fromStdString(camera.getState());
  speedCameraControlReason = QString::fromStdString(camera.getReason());
  speedCameraControlManualTakeover = camera.getManualTakeover();
  cameraSignVisible = fresh && camera.getEnabled() && !cameraEventId.empty() &&
                      speedCameraControlState != "passed" && std::isfinite(camera.getRawLimit()) && camera.getRawLimit() > 0 &&
                      std::isfinite(camera.getAppliedOffset());
  // Never fall back to a cached OSM or nearest warning sign in camera mode.
  speedLimitValid = speedLimitLastValid = cameraSignVisible;
  speedLimit = speedLimitLast = cameraSignVisible ? camera.getRawLimit() * conversion : 0;
  speedLimitOffset = cameraSignVisible ? camera.getAppliedOffset() * conversion : 0;
  speedLimitFinalLast = speedLimitLast + speedLimitOffset;
  cameraRemaining = cameraCountdown.update(cameraEventId, cameraSignVisible ? cameraEventId : "",
                                           camera.getDistance(), camera.getReactionDistance(),
                                           camera.getCountdownValid(), fresh, speedCameraControlState == "passed");
}

void HudRendererSP::updateCameraCruisePresentation(cereal::LongitudinalPlanSP::Reader plan,
                                                   bool fresh, float conversion, float driver_base_kph) {
  cameraSpeedLimitSelected = false;
  const auto camera = plan.getSpeedCameraControl();
  // HudRenderer::updateState has just loaded the driver's virtual setpoint in
  // display units. Present the selected request during an active camera only;
  // do not mutate carState, the remembered base or any control input.
  if (!cameraMode || !fresh || !cameraSignVisible || !camera.getEnabled() || !camera.getActive() ||
      !is_cruise_set || !is_cruise_available || !std::isfinite(set_speed) || set_speed <= 0 ||
      !std::isfinite(driver_base_kph) || driver_base_kph <= 0 || driver_base_kph > 145) return;
  // Match ICBM's existing target contract against the actual km/h driver base,
  // not only vCruiseCluster, which may be inconsistent or differently rounded.
  const float target_mps = plan.getVTarget();
  if (!std::isfinite(target_mps) || target_mps <= 0 || target_mps > driver_base_kph / 3.6f + 1e-5f) return;
  const float target = target_mps * conversion;
  if (!std::isfinite(target) || target <= 0 || target > set_speed + .01f) return;
  set_speed = target;
  cameraSpeedLimitSelected = plan.getLongitudinalPlanSource() ==
                            cereal::LongitudinalPlanSP::LongitudinalPlanSource::SPEED_LIMIT_ASSIST &&
                            plan.getSpeedLimit().getAssist().getActive();
}

QString HudRendererSP::cameraRawStatusText() const {
  if (!cameraMode) return {};
  const bool russian = Params().get("LanguageSetting") == "main_ru";
  auto text = [russian](const char *english, const char *ru) {
    return QString::fromUtf8(russian ? ru : english);
  };
  // Freshness outranks the last event/reason: old camera data cannot establish
  // that the current road is clear. An existing sign must not hide a failure.
  if (!cameraPlanFresh) return text("No planner data", "Нет плана камеры");
  const QString reason = speedCameraControlReason.section(':', 0, 0);
  if ((cameraGpsWeak && !reason.startsWith("odometry_")) || reason == "gps_unreliable") {
    return text("Weak GPS", "Слабый GPS");
  }
  struct Status { const char *reason; const char *english; const char *ru; };
  static const Status statuses[] = {
    {"lmd_unreliable", "No camera data", "Нет данных камер"},
    {"localizer_unreliable", "No GPS", "Нет GPS"},
    {"odometry_tracking", "Speed-based distance", "Путь по скорости"},
    {"odometry_unavailable", "No vehicle speed", "Нет скорости авто"},
    {"camera_control_unavailable", "Control unavailable", "Управление недоступно"},
    {"camera_contract_invalid", "Invalid camera data", "Ошибка данных камер"},
    {"offline_maps_loading", "Reading maps", "Чтение карт"},
    {"offline_maps_unavailable", "No offline maps", "Нет офлайн-карт"},
    {"camera_database_missing", "No camera database", "Нет базы камер"},
    {"camera_database_stale", "Camera database old", "База камер устарела"},
    {"confirming_approach", "Confirming camera", "Проверка камеры"},
    {"waiting_for_motion", "Motion required", "Нужно движение"},
    {"approach_corridor_lost", "Road uncertain", "Дорога не определена"},
    {"road_not_matched", "Road not matched", "Дорога не выбрана"},
    {"position_jump", "GPS position jump", "Скачок GPS"},
    {"awaiting_second_pass_fix", "Confirming passage", "Проверка проезда"},
    {"awaiting_pass_distance", "Confirming passage", "Проверка проезда"},
    {"unreliable_hold", "Camera limit held", "Лимит удержан"},
    {"uncertain_hold", "Camera limit held", "Лимит удержан"},
    {"outside_reaction_zone", "Outside camera zone", "До зоны камеры"},
  };
  QString status;
  for (const auto &entry : statuses) {
    if (reason == entry.reason) { status = text(entry.english, entry.ru); break; }
  }
  if (status.isEmpty() && reason.startsWith("offline_map_")) {
    if (reason.endsWith("_budget") || reason == "offline_map_long_segment") {
      status = text("Map data too large", "Превышен лимит карт");
    } else if (reason == "offline_map_schema_error" || reason == "offline_map_decode_error" ||
               reason == "offline_map_bounds_mismatch" || reason == "offline_map_invalid_coordinate") {
      status = text("Invalid map data", "Ошибка формата карт");
    } else if (reason == "offline_map_permission_denied" || reason == "offline_map_io_error") {
      status = text("Map read error", "Ошибка чтения карт");
    } else if (reason == "offline_map_changed_during_read") {
      status = text("Maps changed", "Карты изменились");
    } else {
      status = text("Map error", "Ошибка карт");
    }
  }
  if (status.isEmpty() && reason.startsWith("camera_database_")) {
    status = text("Camera database error", "Ошибка базы камер");
  }
  if (status.isEmpty()) {
    if (reason == "no_camera" || reason == "route_pass_proven" || reason == "odometry_passed" || speedCameraControlState == "passed") {
      status = reason == "no_camera" && cameraSignVisible ? text("Camera limit held", "Лимит удержан") : text("No cameras", "Камер нет");
    } else if (reason.isEmpty() || reason == "idle" || reason == "camera_limit" ||
               reason == "offline_approach" || reason == "matched") {
      if (!cameraSignVisible) status = text("Waiting for camera", "Ожидание камеры");
    } else if (reason != "camera_limit" && reason != "offline_approach" && reason != "matched" &&
               reason != "awaiting_driver_feedback" && reason != "button_event" &&
               reason != "manual_button" && reason != "button_override") {
      status = text("Camera error", "Ошибка камер");
    }
  }
  // Display the unchanged stock ACC minimum alongside a source failure if both
  // apply. Neither this status nor the reason mapping changes control authority.
  if (cameraSignVisible && (speedCameraControlReason.contains("below_stock_acc_minimum") ||
      speedLimitFinalLast < (is_metric ? 30.0f : 20.0f) - .001f)) {
    if (!status.isEmpty()) status += "\n";
    status += text("Below ACC minimum", "Ниже минимума ACC");
  }
  return status;
}

void HudRendererSP::clearCameraDiagnosticText() {
  cameraDiagnosticText.clear();
  cameraDiagnosticCandidate.clear();
  cameraDiagnosticEventId.clear();
  cameraDiagnosticFirstText.clear();
  cameraDiagnosticCandidateSince = cameraDiagnosticUpdatedAt = -1.;
  cameraDiagnosticDisplayedAt = cameraDiagnosticFirstSince = -1.;
}

void HudRendererSP::updateCameraDiagnosticText(double now_s) {
  // Stabilize only explanatory text. Sign validity, distance and speed targets
  // above continue to follow the current messages immediately.
  if (!cameraMode || speedCameraControlState == "passed" || !std::isfinite(now_s) || now_s < 0) {
    clearCameraDiagnosticText();
    return;
  }
  if (now_s < cameraDiagnosticUpdatedAt ||
      (!cameraEventId.empty() && cameraEventId != cameraDiagnosticEventId)) {
    clearCameraDiagnosticText();
    cameraDiagnosticEventId = cameraEventId;
  }
  cameraDiagnosticUpdatedAt = now_s;
  const QString candidate = cameraRawStatusText();
  if (!candidate.isEmpty() && candidate != cameraDiagnosticText) {
    if (cameraDiagnosticFirstSince < 0) {
      cameraDiagnosticFirstText = candidate;
      cameraDiagnosticFirstSince = now_s;
    }
  } else {
    cameraDiagnosticFirstText.clear();
    cameraDiagnosticFirstSince = -1.;
  }
  if (candidate == cameraDiagnosticText) {
    cameraDiagnosticCandidate.clear();
    cameraDiagnosticCandidateSince = -1.;
    return;
  }
  if (cameraDiagnosticCandidateSince < 0 || candidate != cameraDiagnosticCandidate) {
    cameraDiagnosticCandidate = candidate;
    cameraDiagnosticCandidateSince = now_s;
  }
  auto accept = [&](const QString &text) {
    cameraDiagnosticText = text;
    cameraDiagnosticDisplayedAt = now_s;
    cameraDiagnosticCandidate.clear();
    cameraDiagnosticCandidateSince = -1.;
    cameraDiagnosticFirstText.clear();
    cameraDiagnosticFirstSince = -1.;
  };
  const double stable_for = candidate.isEmpty() ? 1.0 : .7;
  // mapd updates at 1 Hz. Candidate filtering alone would still alternate text
  // every second, so each accepted diagnostic stays readable for at least 2 s.
  const bool readable = cameraDiagnosticText.isEmpty() || now_s - cameraDiagnosticDisplayedAt + 1e-9 >= 2.;
  if (readable && now_s - cameraDiagnosticCandidateSince + 1e-9 >= stable_for) {
    accept(candidate);
  } else if (readable && cameraDiagnosticFirstSince >= 0 &&
             now_s - cameraDiagnosticFirstSince + 1e-9 >= 2.) {
    // Continuous mixed failures must replace stale text too: otherwise an
    // earlier "No cameras" could hide alternating GPS/localization failures.
    const QString first = cameraDiagnosticFirstText;
    accept(first);
  }
}

QString HudRendererSP::cameraStatusText() const {
  return cameraDiagnosticText;
}

void HudRendererSP::drawCameraStatus(QPainter &p, const QRect &sign_rect) {
  const QString status = cameraStatusText();
  if (status.isEmpty()) return;
  p.save();
  p.setFont(InterFont(28, QFont::DemiBold));
  p.setPen(Qt::white);
  p.drawText(QRect(sign_rect.left() - 80, sign_rect.bottom() + 15, sign_rect.width() + 160, status.contains("\n") ? 90 : 50), Qt::AlignCenter, status);
  p.restore();
}

void HudRendererSP::drawCameraCountdown(QPainter &p, const QRect &sign_rect, const QRect &offset_rect) {
  if (!cameraMode || !cameraSignVisible || !cameraRemaining) return;
  const QString text = tr("%1 m").arg(*cameraRemaining);
  p.save();
  p.setFont(InterFont(30, QFont::Bold));
  const int height = 54;
  const int width = std::max(84, p.fontMetrics().horizontalAdvance(text) + 24);
  const auto position = camera_ui::oppositeOffset(
    {double(sign_rect.x()), double(sign_rect.y()), double(sign_rect.width()), double(sign_rect.height())},
    {double(offset_rect.x()), double(offset_rect.y()), double(offset_rect.width()), double(offset_rect.height())}, width, height);
  // Keep the wide 1000 m label out of the unchanged set-speed box at left.
  // It remains on the upper-left corner of this same sign.
  const QRect badge(std::max(qRound(position.x), sign_rect.left() - 20),
                    std::max(8, qRound(position.y)), width, height);
  p.setPen(QPen(QColor(77, 77, 77), 4));
  p.setBrush(Qt::black);
  p.drawRoundedRect(badge, height / 2, height / 2);
  p.setPen(Qt::white);
  p.drawText(badge, Qt::AlignCenter, text);
  p.restore();
}

void HudRendererSP::drawText(QPainter &p, int x, int y, const QString &text, QColor color) {
  QRect real_rect = p.fontMetrics().boundingRect(text);
  real_rect.moveCenter({x, y - real_rect.height() / 2});
  p.setPen(color);
  p.drawText(real_rect.x(), real_rect.bottom(), text);
}

bool HudRendererSP::pulseElement(int frame) {
  if (frame % UI_FREQ < (UI_FREQ / 2.5)) {
    return false;
  }

  return true;
}

void HudRendererSP::drawSmartCruiseControlOnroadIcon(QPainter &p, const QRect &surface_rect, int x_offset, int y_offset, std::string name) {
  int x = surface_rect.center().x();
  int y = surface_rect.height() / 4;

  QString text = QString::fromStdString(name);
  QFont font = InterFont(36, QFont::Bold);
  p.setFont(font);

  QFontMetrics fm(font);

  int padding_v = 5;
  int box_width = 160;
  int box_height = fm.height() + padding_v * 2;

  QRectF bg_rect(x - (box_width / 2) + x_offset,
                 y - (box_height / 2) + y_offset,
                 box_width, box_height);

  QPainterPath boxPath;
  boxPath.addRoundedRect(bg_rect, 10, 10);

  int text_w = fm.horizontalAdvance(text);
  qreal baseline_y = bg_rect.top() + padding_v + fm.ascent();
  qreal text_x = bg_rect.center().x() - (text_w / 2.0);

  QPainterPath textPath;
  textPath.addText(QPointF(text_x, baseline_y), font, text);
  boxPath = boxPath.subtracted(textPath);

  p.setPen(Qt::NoPen);
  p.setBrush(longOverride ? QColor(0x91, 0x9b, 0x95, 0xf1) : QColor(0, 0xff, 0, 0xff));
  p.drawPath(boxPath);
}

int HudRendererSP::drawRightDevUIElement(QPainter &p, int x, int y, const QString &value, const QString &label, const QString &units, QColor &color) {

  p.setFont(InterFont(28, QFont::Bold));
  x += 92;
  y += 80;
  drawText(p, x, y, label);

  p.setFont(InterFont(30 * 2, QFont::Bold));
  y += 65;
  drawText(p, x, y, value, color);

  p.setFont(InterFont(28, QFont::Bold));

  if (units.length() > 0) {
    p.save();
    x += 120;
    y -= 25;
    p.translate(x, y);
    p.rotate(-90);
    drawText(p, 0, 0, units);
    p.restore();
  }

  return 130;
}

void HudRendererSP::drawRightDevUI(QPainter &p, int x, int y) {
  int rh = 5;
  int ry = y;

  UiElement dRelElement = DeveloperUi::getDRel(lead_status, lead_d_rel);
  rh += drawRightDevUIElement(p, x, ry, dRelElement.value, dRelElement.label, dRelElement.units, dRelElement.color);
  ry = y + rh;

  UiElement vRelElement = DeveloperUi::getVRel(lead_status, lead_v_rel, is_metric, speedUnit);
  rh += drawRightDevUIElement(p, x, ry, vRelElement.value, vRelElement.label, vRelElement.units, vRelElement.color);
  ry = y + rh;

  UiElement steeringAngleDegElement = DeveloperUi::getSteeringAngleDeg(angleSteers, latActive, steerOverride);
  rh += drawRightDevUIElement(p, x, ry, steeringAngleDegElement.value, steeringAngleDegElement.label, steeringAngleDegElement.units, steeringAngleDegElement.color);
  ry = y + rh;

  UiElement actuatorsOutputLateralElement = DeveloperUi::getActuatorsOutputLateral(steerControlType, actuators, desiredCurvature, vEgo, roll, latActive, steerOverride);
  rh += drawRightDevUIElement(p, x, ry, actuatorsOutputLateralElement.value, actuatorsOutputLateralElement.label, actuatorsOutputLateralElement.units, actuatorsOutputLateralElement.color);
  ry = y + rh;

  UiElement actualLateralAccelElement = DeveloperUi::getActualLateralAccel(curvature, vEgo, roll, latActive, steerOverride);
  rh += drawRightDevUIElement(p, x, ry, actualLateralAccelElement.value, actualLateralAccelElement.label, actualLateralAccelElement.units, actualLateralAccelElement.color);
}

int HudRendererSP::drawBottomDevUIElement(QPainter &p, int x, int y, const QString &value, const QString &label, const QString &units, QColor &color) {
  p.setFont(InterFont(38, QFont::Bold));
  QFontMetrics fm(p.font());
  QRect init_rect = fm.boundingRect(label + " ");
  QRect real_rect = fm.boundingRect(init_rect, 0, label + " ");
  real_rect.moveCenter({x, y});

  QRect init_rect2 = fm.boundingRect(value);
  QRect real_rect2 = fm.boundingRect(init_rect2, 0, value);
  real_rect2.moveTop(real_rect.top());
  real_rect2.moveLeft(real_rect.right() + 10);

  QRect init_rect3 = fm.boundingRect(units);
  QRect real_rect3 = fm.boundingRect(init_rect3, 0, units);
  real_rect3.moveTop(real_rect.top());
  real_rect3.moveLeft(real_rect2.right() + 10);

  p.setPen(Qt::white);
  p.drawText(real_rect, Qt::AlignLeft | Qt::AlignVCenter, label);

  p.setPen(color);
  p.drawText(real_rect2, Qt::AlignRight | Qt::AlignVCenter, value);
  p.drawText(real_rect3, Qt::AlignLeft | Qt::AlignVCenter, units);
  return 430;
}

void HudRendererSP::drawBottomDevUI(QPainter &p, int x, int y) {
  int rw = 90;

  UiElement aEgoElement = DeveloperUi::getAEgo(aEgo);
  rw += drawBottomDevUIElement(p, rw, y, aEgoElement.value, aEgoElement.label, aEgoElement.units, aEgoElement.color);

  UiElement vEgoLeadElement = DeveloperUi::getVEgoLead(lead_status, lead_v_rel, vEgo, is_metric, speedUnit);
  rw += drawBottomDevUIElement(p, rw, y, vEgoLeadElement.value, vEgoLeadElement.label, vEgoLeadElement.units, vEgoLeadElement.color);

  if (torqueLateral && torquedUseParams) {
    UiElement frictionCoefficientFilteredElement = DeveloperUi::getFrictionCoefficientFiltered(frictionCoefficientFiltered, liveValid);
    rw += drawBottomDevUIElement(p, rw, y, frictionCoefficientFilteredElement.value, frictionCoefficientFilteredElement.label, frictionCoefficientFilteredElement.units, frictionCoefficientFilteredElement.color);

    UiElement latAccelFactorFilteredElement = DeveloperUi::getLatAccelFactorFiltered(latAccelFactorFiltered, liveValid);
    rw += drawBottomDevUIElement(p, rw, y, latAccelFactorFilteredElement.value, latAccelFactorFilteredElement.label, latAccelFactorFilteredElement.units, latAccelFactorFilteredElement.color);
  } else {
    UiElement steeringTorqueEpsElement = DeveloperUi::getSteeringTorqueEps(steeringTorqueEps);
    rw += drawBottomDevUIElement(p, rw, y, steeringTorqueEpsElement.value, steeringTorqueEpsElement.label, steeringTorqueEpsElement.units, steeringTorqueEpsElement.color);

    UiElement bearingDegElement = DeveloperUi::getBearingDeg(bearingAccuracyDeg, bearingDeg);
    rw += drawBottomDevUIElement(p, rw, y, bearingDegElement.value, bearingDegElement.label, bearingDegElement.units, bearingDegElement.color);
  }

  UiElement altitudeElement = DeveloperUi::getAltitude(gpsAccuracy, altitude);
  rw += drawBottomDevUIElement(p, rw, y, altitudeElement.value, altitudeElement.label, altitudeElement.units, altitudeElement.color);
}

bool HudRendererSP::speedLimitSignVisible() const {
  return cameraMode || cameraAwaitRoadPlan || speedLimitMode != SpeedLimitMode::OFF;
}

QString HudRendererSP::speedLimitOffsetText() {
  if (speedLimitValid || speedLimitLastValid) {
    return std::isfinite(speedLimitOffset) && speedLimitOffset != 0
             ? QString::number(std::nearbyint(speedLimitOffset)) : QString();
  }
  // Fixed values are already stored in the selected km/h or mph units.
  // Without a raw limit, display a percentage as configured rather than
  // pretending that it is an applied km/h/mph allowance.
  bool type_ok = false, value_ok = false;
  const int type = QString::fromStdString(params.get("SpeedLimitOffsetType")).toInt(&type_ok);
  const int value = QString::fromStdString(params.get("SpeedLimitValueOffset")).toInt(&value_ok);
  if (!type_ok || !value_ok || value == 0) return {};
  if (type == static_cast<int>(SpeedLimitOffsetType::FIXED)) return QString::number(value);
  if (type == static_cast<int>(SpeedLimitOffsetType::PERCENT)) return QString::number(value) + "%";
  return {};
}

void HudRendererSP::drawSpeedLimitSigns(QPainter &p, QRect &sign_rect) {
  bool speedLimitWarningEnabled = speedLimitMode >= SpeedLimitMode::WARNING;  // TODO-SP: update to include SpeedLimitMode::ASSIST
  bool hasSpeedLimit = speedLimitValid || speedLimitLastValid;
  bool overspeed = hasSpeedLimit && std::nearbyint(speedLimitFinalLast) < std::nearbyint(speed);
  QString speedLimitStr = hasSpeedLimit ? QString::number(std::nearbyint(speedLimitLast)) : "---";

  // The configured allowance remains visible when no numeric limit is known.
  const QString speedLimitSubText = speedLimitOffsetText();

  float speedLimitSubTextFactor = is_metric ? 0.5 : 0.6;
  if (speedLimitSubText.size() >= 3) {
    speedLimitSubTextFactor = 0.475;
  }

  int alpha = 255;
  QColor red_color = QColor(255, 0, 0, alpha);
  QColor speed_color = (speedLimitWarningEnabled && overspeed) ? red_color :
                       (!speedLimitValid && speedLimitLastValid ? QColor(0x91, 0x9b, 0x95, 0xf1) : QColor(0, 0, 0, alpha));

  if (is_metric) {
    // EU Vienna Convention style circular sign
    QRect vienna_rect = sign_rect;
    int circle_size = std::min(vienna_rect.width(), vienna_rect.height());
    QRect circle_rect(vienna_rect.x(), vienna_rect.y(), circle_size, circle_size);

    if (vienna_rect.width() > vienna_rect.height()) {
      circle_rect.moveLeft(vienna_rect.x() + (vienna_rect.width() - circle_size) / 2);
    } else if (vienna_rect.height() > vienna_rect.width()) {
      circle_rect.moveTop(vienna_rect.y() + (vienna_rect.height() - circle_size) / 2);
    }

    // White background circle
    p.setPen(Qt::NoPen);
    p.setBrush(QColor(255, 255, 255, alpha));
    p.drawEllipse(circle_rect);

    // Red border ring with color coding
    QRect red_ring = circle_rect;

    p.setBrush(red_color);
    p.drawEllipse(red_ring);

    // Center white circle for text
    int ring_size = circle_size * 0.12;
    QRect center_circle = red_ring.adjusted(ring_size, ring_size, -ring_size, -ring_size);
    p.setBrush(QColor(255, 255, 255, alpha));
    p.drawEllipse(center_circle);

    // Speed value, smaller font for 3+ digits
    int font_size = (speedLimitStr.size() >= 3) ? 70 : 85;
    p.setFont(InterFont(font_size, QFont::Bold));

    p.setPen(speed_color);
    p.drawText(center_circle, Qt::AlignCenter, speedLimitStr);

    const int badge_size = circle_size * 0.4;
    const int badge_overlap = badge_size * 0.25;
    const QRect badge_anchor(circle_rect.right() - badge_size / 1.25 + badge_overlap,
                             circle_rect.top() - badge_size / 1.75 + badge_overlap, badge_size, badge_size);
    drawCameraCountdown(p, circle_rect, badge_anchor);

    // Offset value in small circular box
    if (!speedLimitSubText.isEmpty()) {
      int offset_circle_size = circle_size * 0.4;
      int overlap = offset_circle_size * 0.25;
      QRect offset_circle_rect(
        circle_rect.right() - offset_circle_size/1.25 + overlap,
        circle_rect.top() - offset_circle_size/1.75 + overlap,
        offset_circle_size,
        offset_circle_size
      );

      p.setPen(QPen(QColor(77, 77, 77, 255), 6));
      p.setBrush(QColor(0, 0, 0, alpha));
      p.drawEllipse(offset_circle_rect);

      p.setFont(InterFont(offset_circle_size * speedLimitSubTextFactor, QFont::Bold));
      p.setPen(QColor(255, 255, 255, alpha));
      p.drawText(offset_circle_rect, Qt::AlignCenter, speedLimitSubText);
    }
  } else {
    // US/Canada MUTCD style sign
    p.setPen(Qt::NoPen);
    p.setBrush(QColor(255, 255, 255, alpha));
    p.drawRoundedRect(sign_rect, 32, 32);

    // Inner border with violation color coding
    QRect inner_rect = sign_rect.adjusted(10, 10, -10, -10);
    QColor border_color = QColor(0, 0, 0, alpha);

    p.setPen(QPen(border_color, 4));
    p.setBrush(QColor(255, 255, 255, alpha));
    p.drawRoundedRect(inner_rect, 22, 22);

    // "SPEED LIMIT" text
    p.setFont(InterFont(40, QFont::DemiBold));
    p.setPen(QColor(0, 0, 0, alpha));
    p.drawText(inner_rect.adjusted(0, 10, 0, 0), Qt::AlignTop | Qt::AlignHCenter, tr("SPEED"));
    p.drawText(inner_rect.adjusted(0, 50, 0, 0), Qt::AlignTop | Qt::AlignHCenter, tr("LIMIT"));

    // Speed value with color coding
    p.setFont(InterFont(90, QFont::Bold));

    p.setPen(speed_color);
    p.drawText(inner_rect.adjusted(0, 80, 0, 0), Qt::AlignTop | Qt::AlignHCenter, speedLimitStr);

    const int badge_size = sign_rect.width() * 0.4;
    const int badge_overlap = badge_size * 0.25;
    const QRect badge_anchor(sign_rect.right() - badge_size / 1.5 + badge_overlap,
                             sign_rect.top() - badge_size / 1.25 + badge_overlap, badge_size, badge_size);
    drawCameraCountdown(p, sign_rect, badge_anchor);

    // Offset value in small box
    if (!speedLimitSubText.isEmpty()) {
      int offset_box_size = sign_rect.width() * 0.4;
      int overlap = offset_box_size * 0.25;
      QRect offset_box_rect(
        sign_rect.right() - offset_box_size/1.5 + overlap,
        sign_rect.top() - offset_box_size/1.25 + overlap,
        offset_box_size,
        offset_box_size
      );

      int corner_radius = offset_box_size * 0.2;
      p.setPen(QPen(QColor(77, 77, 77, 255), 6));
      p.setBrush(QColor(0, 0, 0, alpha));
      p.drawRoundedRect(offset_box_rect, corner_radius, corner_radius);

      p.setFont(InterFont(offset_box_size * speedLimitSubTextFactor, QFont::Bold));
      p.setPen(QColor(255, 255, 255, alpha));
      p.drawText(offset_box_rect, Qt::AlignCenter, speedLimitSubText);
    }
  }
}

void HudRendererSP::drawUpcomingSpeedLimit(QPainter &p, const QRect &surface_rect) {
  bool speed_limit_ahead = speedLimitAheadValid && speedLimitAhead > 0 && speedLimitAhead != speedLimit && speedLimitAheadValidFrame > 0 &&
                           speedLimitSource == cereal::LongitudinalPlanSP::SpeedLimit::Source::MAP;
  if (!speed_limit_ahead) {
    return;
  }

  auto roundToInterval = [&](float distance, int interval, int threshold) {
    int base = static_cast<int>(distance / interval) * interval;
    return (distance - base >= threshold) ? base + interval : base;
  };

  auto outputDistance = [&] {
    if (is_metric) {
      if (speedLimitAheadDistance < 50) return tr("Near");
      if (speedLimitAheadDistance >= 1000) return QString::number(speedLimitAheadDistance * METER_TO_KM, 'f', 1) + QObject::tr(" km");

      int rounded = (speedLimitAheadDistance < 200) ? std::max(10, roundToInterval(speedLimitAheadDistance, 10, 5)) : roundToInterval(speedLimitAheadDistance, 100, 50);
      return QString::number(rounded) + QObject::tr(" m");
    } else {
      float distance_ft = speedLimitAheadDistance * METER_TO_FOOT;
      if (distance_ft < 100) return tr("Near");
      if (distance_ft >= 900) return QString::number(speedLimitAheadDistance * METER_TO_MILE, 'f', 1) + QObject::tr(" mi");

      int rounded = (distance_ft < 500) ? std::max(50, roundToInterval(distance_ft, 50, 25)) : roundToInterval(distance_ft, 100, 50);
      return QString::number(rounded) + QObject::tr(" ft");
    }
  };

  QString speedStr = QString::number(std::nearbyint(speedLimitAhead));
  QString distanceStr = outputDistance();

  // Position below current speed limit sign
  const int sign_width = is_metric ? 200 : 172;
  const int sign_x = is_metric ? 280 : 272;
  const int sign_y = 45;
  const int sign_height = 204;

  const int ahead_width = cameraLayoutActive ? 240 : 170;
  const int ahead_height = 160;
  const int ahead_x = sign_x + (sign_width - ahead_width) / 2;
  const int ahead_y = sign_y + sign_height + 10;

  QRect ahead_rect(ahead_x, ahead_y, ahead_width, ahead_height);
  if (cameraLayoutActive) {
    const QRect card = cameraOverlayRect(surface_rect);
    ahead_rect.moveTopLeft(QPoint(card.left() + 352, card.bottom() + 24));
  }

  p.setPen(QPen(QColor(255, 255, 255, 100), 3));
  p.setBrush(QColor(0, 0, 0, 180));
  p.drawRoundedRect(ahead_rect, 16, 16);

  // "AHEAD" label
  p.setFont(InterFont(40, QFont::DemiBold));
  p.setPen(QColor(200, 200, 200, 255));
  p.drawText(ahead_rect.adjusted(0, 4, 0, 0), Qt::AlignTop | Qt::AlignHCenter, tr("AHEAD"));

  // Speed value
  p.setFont(InterFont(70, QFont::Bold));
  p.setPen(QColor(255, 255, 255, 255));
  p.drawText(ahead_rect.adjusted(0, 38, 0, 0), Qt::AlignTop | Qt::AlignHCenter, speedStr);

  // Distance
  p.setFont(InterFont(40, QFont::Normal));
  p.setPen(QColor(180, 180, 180, 255));
  p.drawText(ahead_rect.adjusted(0, 110, 0, 0), Qt::AlignTop | Qt::AlignHCenter, distanceStr);
}

void HudRendererSP::drawRoadName(QPainter &p, const QRect &surface_rect) {
  if (!roadName || roadNameStr.isEmpty()) return;

  // Measure text to size container
  p.setFont(InterFont(46, QFont::DemiBold));
  QFontMetrics fm(p.font());

  int text_width = fm.horizontalAdvance(roadNameStr);
  int padding = 40;
  int rect_width = text_width + padding;

  // Constrain to reasonable bounds
  int min_width = 200;
  int max_width = surface_rect.width() - 40;
  rect_width = std::max(min_width, std::min(rect_width, max_width));

  // Center at top of screen
  QRect road_rect(surface_rect.width() / 2 - rect_width / 2, -4, rect_width, 60);

  p.setPen(Qt::NoPen);
  p.setBrush(QColor(0, 0, 0, 120));
  p.drawRoundedRect(road_rect, 12, 12);

  p.setPen(QColor(255, 255, 255, 200));

  // Truncate if still too long
  QString truncated = fm.elidedText(roadNameStr, Qt::ElideRight, road_rect.width() - 20);
  p.drawText(road_rect, Qt::AlignCenter, truncated);
}

void HudRendererSP::drawSpeedLimitPreActiveArrow(QPainter &p, QRect &sign_rect) {
  const int sign_margin = 12;
  const int arrow_spacing = sign_margin * 1.4;
  int arrow_x = sign_rect.right() + arrow_spacing;

  int _set_speed = std::nearbyint(set_speed);
  int _speed_limit_final_last = std::nearbyint(speedLimitFinalLast);

  // Calculate the vertical offset using a sinusoidal function for smooth bouncing
  double bounce_frequency = 2.0 * M_PI / UI_FREQ;  // 20 frames for one full oscillation
  int bounce_offset = 20 * sin(speedLimitAssistFrame * bounce_frequency);  // Adjust the amplitude (20 pixels) as needed

  if (_set_speed < _speed_limit_final_last) {
    QPoint iconPosition(arrow_x, sign_rect.center().y() - plus_arrow_up_img.height() / 2 + bounce_offset);
    p.drawPixmap(iconPosition, plus_arrow_up_img);
  } else if (_set_speed > _speed_limit_final_last) {
    QPoint iconPosition(arrow_x, sign_rect.center().y() - minus_arrow_down_img.height() / 2 - bounce_offset);
    p.drawPixmap(iconPosition, minus_arrow_down_img);
  }
}

void HudRendererSP::drawSetSpeedSP(QPainter &p, const QRect &surface_rect) {
  // Draw outer box + border to contain set speed
  const QSize default_size = {172, 204};
  QSize set_speed_size = is_metric ? QSize(200, 204) : default_size;
  QRect set_speed_rect(QPoint(60 + (default_size.width() - set_speed_size.width()) / 2, 45), set_speed_size);

  // Draw set speed box
  p.setPen(QPen(QColor(255, 255, 255, 75), 6));
  p.setBrush(QColor(0, 0, 0, 166));
  if (!cameraLayoutActive) p.drawRoundedRect(set_speed_rect, 32, 32);

  // Colors based on status
  QColor max_color = QColor(0xa6, 0xa6, 0xa6, 0xff);
  QColor set_speed_color = QColor(0x72, 0x72, 0x72, 0xff);
  if (is_cruise_set) {
    set_speed_color = QColor(255, 255, 255);
    if (speedLimitAssistActive && (!cameraMode || cameraSpeedLimitSelected)) {
      set_speed_color = longOverride ? QColor(0x91, 0x9b, 0x95, 0xff) : QColor(0, 0xff, 0, 0xff);
      max_color = longOverride ? QColor(0x91, 0x9b, 0x95, 0xff) : QColor(0x80, 0xd8, 0xa6, 0xff);
    } else {
      if (status == STATUS_DISENGAGED) {
        max_color = QColor(255, 255, 255);
      } else if (status == STATUS_OVERRIDE) {
        max_color = QColor(0x91, 0x9b, 0x95, 0xff);
      } else {
        max_color = QColor(0x80, 0xd8, 0xa6, 0xff);
      }
    }
  }

  // Draw "MAX" or carState.cruiseState.speedCluster (when ICBM is active) text
  if (!pcmCruiseSpeed && carControlEnabled) {
    if (std::nearbyint(set_speed) != std::nearbyint(speedCluster)) {
      icbm_active_counter = 3 * UI_FREQ;
    } else if (icbm_active_counter > 0) {
      icbm_active_counter--;
    }
  } else {
    icbm_active_counter = 0;
  }
  int max_str_size = (icbm_active_counter != 0) ? 60 : 40;
  int max_str_y = (icbm_active_counter != 0) ? 15 : 27;
  QString max_str = (icbm_active_counter != 0) ? QString::number(std::nearbyint(speedCluster)) : tr("MAX");

  if (cameraLayoutActive) {
    const QRect card = cameraOverlayRect(surface_rect);
    cameraOutlinedText(p, QRect(card.left() + 24, card.top() + 14, 304, 44), max_str,
                       icbm_active_counter != 0 ? 40 : 32, max_color);
    cameraOutlinedText(p, QRect(card.left() + 24, card.top() + 62, 304, 112),
                       is_cruise_set && is_cruise_available ? QString::number(std::nearbyint(set_speed)) : "\u2014", 90, set_speed_color);
    return;
  }
  p.setFont(InterFont(max_str_size, QFont::DemiBold));
  p.setPen(max_color);
  p.drawText(set_speed_rect.adjusted(0, max_str_y, 0, 0), Qt::AlignTop | Qt::AlignHCenter, max_str);

  // Draw set speed
  QString setSpeedStr = is_cruise_set ? QString::number(std::nearbyint(set_speed)) : "–";
  p.setFont(InterFont(90, QFont::Bold));
  p.setPen(set_speed_color);
  p.drawText(set_speed_rect.adjusted(0, 77, 0, 0), Qt::AlignTop | Qt::AlignHCenter, setSpeedStr);
}

void HudRendererSP::drawE2eAlert(QPainter &p, const QRect &surface_rect, const QString &alert_alt_text) {
  if (!allow_e2e_alerts) return;

  int x = surface_rect.right() - e2e_alert_size - (devUiInfo > 0 ? 180 : 100) - (UI_BORDER_SIZE * 3);
  int y = surface_rect.center().y() + 20;
  QRect alertRect(x - e2e_alert_size, y - e2e_alert_size, e2e_alert_size * 2, e2e_alert_size * 2);

  // Alert Circle
  QPoint center = alertRect.center();
  QColor frameColor;
  if (!alert_alt_text.isEmpty()) frameColor = QColor(255, 255, 255, 75);
  else frameColor = pulseElement(e2eAlertFrame) ? QColor(255, 255, 255, 75) : QColor(0, 255, 0, 75);
  p.setPen(QPen(frameColor, 15));
  p.setBrush(QColor(0, 0, 0, 190));
  p.drawEllipse(center, e2e_alert_size, e2e_alert_size);

  // Alert Text
  QColor txtColor;
  QFont font;
  int alert_bottom_adjustment;
  if (!alert_alt_text.isEmpty()) {
    font = InterFont(100, QFont::Bold);
    alert_bottom_adjustment = 5;
    txtColor = QColor(255, 255, 255, 255);
  } else {
    font = InterFont(48, QFont::Bold);
    alert_bottom_adjustment = 7;
    txtColor = pulseElement(e2eAlertFrame) ? QColor(255, 255, 255, 255) : QColor(0, 255, 0, 190);
  }
  p.setPen(txtColor);
  p.setFont(font);
  QFontMetrics fm(p.font());
  QRect textRect = fm.boundingRect(alertRect, Qt::TextWordWrap, alert_text);
  textRect.moveCenter({alertRect.center().x(), alertRect.center().y()});
  textRect.moveBottom(alertRect.bottom() - alertRect.height() / alert_bottom_adjustment);
  p.drawText(textRect, Qt::AlignCenter, alert_text);

  if (!alert_alt_text.isEmpty()) {
    // Alert Alternate Text
    p.setFont(InterFont(80, QFont::Bold));
    p.setPen(QColor(255, 175, 3, 240));
    QFontMetrics fmt(p.font());
    QRect topTextRect = fmt.boundingRect(alertRect, Qt::TextWordWrap, alert_alt_text);
    topTextRect.moveCenter({alertRect.center().x(), alertRect.center().y()});
    topTextRect.moveTop(alertRect.top() + alertRect.height() / 3.5);
    p.drawText(topTextRect, Qt::AlignCenter, alert_alt_text);
  } else {
    // Alert Image instead of Top Text
    QPointF pixmapCenterOffset = QPointF(alert_img.width() / 2.0, alert_img.height() / 2.0);
    QPointF drawPoint = center - pixmapCenterOffset;
    p.drawPixmap(drawPoint, alert_img);
  }
}

void HudRendererSP::drawCurrentSpeedSP(QPainter &p, const QRect &surface_rect) {
  QString speedStr = QString::number(std::nearbyint(speed));

  p.setFont(InterFont(176, QFont::Bold));
  HudRenderer::drawText(p, surface_rect.center().x(), 210, speedStr);

  p.setFont(InterFont(66));
  HudRenderer::drawText(p, surface_rect.center().x(), 290, is_metric ? tr("km/h") : tr("mph"), 200);
}

void HudRendererSP::drawBlinker(QPainter &p, const QRect &surface_rect) {
  const bool hazard = leftBlinkerOn && rightBlinkerOn;
  int blinkerStatus = hazard ? 2 : (leftBlinkerOn || rightBlinkerOn) ? 1 : 0;

  if (!leftBlinkerOn && !rightBlinkerOn) {
    blinkerFrameCounter = 0;
    lastBlinkerStatus = 0;
    return;
  }

  if (blinkerStatus != lastBlinkerStatus) {
    blinkerFrameCounter = 0;
    lastBlinkerStatus = blinkerStatus;
  }

  ++blinkerFrameCounter;

  const int BLINKER_COOLDOWN_FRAMES = UI_FREQ / 10;
  if (blinkerFrameCounter < BLINKER_COOLDOWN_FRAMES) {
    return;
  }

  const int circleRadius = 60;
  const int arrowLength = 60;
  const int x_gap = 160;
  const int y_offset = 272;

  const int centerX = surface_rect.center().x();

  const QPen bgBorder(Qt::white, 5);
  const QPen arrowPen(Qt::NoPen);

  p.save();

  auto drawArrow = [&](int cx, int cy, int dir, const QBrush &arrowBrush) {
    const int bodyLength = arrowLength / 2;
    const int bodyWidth = arrowLength / 2;
    const int headLength = arrowLength / 2;
    const int headWidth = arrowLength;

    QPolygon arrow;
    arrow.reserve(7);
    arrow << QPoint(cx - dir * bodyLength, cy - bodyWidth / 2)
        << QPoint(cx, cy - bodyWidth / 2)
        << QPoint(cx, cy - headWidth / 2)
        << QPoint(cx + dir * headLength, cy)
        << QPoint(cx, cy + headWidth / 2)
        << QPoint(cx, cy + bodyWidth / 2)
        << QPoint(cx - dir * bodyLength, cy + bodyWidth / 2);

    p.setPen(arrowPen);
    p.setBrush(arrowBrush);
    p.drawPolygon(arrow);
  };

  auto drawCircle = [&](int cx, int cy, const QBrush &bgBrush) {
    p.setPen(bgBorder);
    p.setBrush(bgBrush);
    p.drawEllipse(QPoint(cx, cy), circleRadius, circleRadius);
  };

  struct BlinkerSide { bool on; int dir; bool blocked; int cx; };
  const std::array<BlinkerSide, 2> sides = {{
    {leftBlinkerOn, -1, hazard ? true : (leftBlinkerOn  && leftBlindspot), centerX - x_gap},
    {rightBlinkerOn, 1, hazard ? true : (rightBlinkerOn && rightBlindspot), centerX + x_gap},
  }};

  for (const auto &s: sides) {
    if (!s.on) continue;

    QColor bgColor = s.blocked ? QColor(135, 23, 23) : QColor(23, 134, 68);
    QColor arrowColor = s.blocked ? QColor(66, 12, 12) : QColor(12, 67, 34);
    if (pulseElement(blinkerFrameCounter)) arrowColor = Qt::white;

    const QBrush bgBrush(bgColor);
    const QBrush arrowBrush(arrowColor);

    drawCircle(s.cx, y_offset, bgBrush);
    drawArrow(s.cx, y_offset, s.dir, arrowBrush);
  }

  p.restore();
}
