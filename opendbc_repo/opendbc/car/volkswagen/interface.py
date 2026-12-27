import numpy as np

from opendbc.car import get_safety_config, structs
from opendbc.car.interfaces import CarInterfaceBase, LinearLateralAccelCallbackType
from opendbc.car.volkswagen.carcontroller import CarController
from opendbc.car.volkswagen.carstate import CarState
from opendbc.car.volkswagen.values import CanBus, CAR, CarControllerParams, NetworkLocation, TransmissionType, VolkswagenFlags, VolkswagenSafetyFlags

# The 10 Nm PQ35 rack needs less torque per m/s^2 the harder the curve: torque = a / (latAccelFactor * (1 + k * |a|)).
# Measured on the short Caddy only. Below 30 km/h the straight line stays: there the car does not overshoot the demand.
# LiveTorqueParameters learned with another k are worthless: bump VERSION in torqued.py together with it.
NON_LINEAR_TORQUE_PARAMS = {
  CAR.VOLKSWAGEN_CADDY_10_20: 0.36,
}
NON_LINEAR_TORQUE_SPEED = [30. / 3.6, 40. / 3.6]  # m/s, fades in


class CarInterface(CarInterfaceBase):
  CarState = CarState
  CarController = CarController

  def update(self, can_packets):
    if self.CP.flags & VolkswagenFlags.PQ:
      coordinator = getattr(self.CC, "icbm_coordinator", None)
      if coordinator is not None:
        for timestamp, records in can_packets:
          for address, data, src in records:
            coordinator.observe(timestamp, address, data, src)
        self.CS.icbm_echo_snapshot = coordinator.snapshot()

    return super().update(can_packets)

  @classmethod
  def get_linear_lateral_accel_function(cls, CP: structs.CarParams) -> LinearLateralAccelCallbackType:
    k = NON_LINEAR_TORQUE_PARAMS.get(CP.carFingerprint)
    if k is None:
      return cls.get_linear_lateral_accel_default

    def linear_lateral_accel(lateral_acceleration: float, v_ego: float) -> float:
      curve = k * float(np.interp(v_ego, NON_LINEAR_TORQUE_SPEED, [0., 1.]))
      return lateral_acceleration / (1. + curve * abs(lateral_acceleration))
    return linear_lateral_accel

  @staticmethod
  def get_live_torque_steer_range(CP: structs.CarParams) -> float:
    # 10 Nm at full torque instead of the stock 3 Nm: 1 m/s^2 takes a fifth of it, the outer buckets would never fill
    if CP.carFingerprint in NON_LINEAR_TORQUE_PARAMS:
      return CarControllerParams.STEER_MAX / CarControllerParams(CP).STEER_MAX
    return 1.0

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate: CAR, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:
    ret.brand = "volkswagen"
    ret.radarUnavailable = True

    if ret.flags & VolkswagenFlags.PQ:
      # Set global PQ35/PQ46/NMS parameters
      safety_configs = [get_safety_config(structs.CarParams.SafetyModel.volkswagenPq)]
      ret.enableBsm = 0x3BA in fingerprint[0]  # SWA_1

      if 0x440 in fingerprint[0] or docs:  # Getriebe_1
        ret.transmissionType = TransmissionType.automatic
      else:
        ret.transmissionType = TransmissionType.manual

      if any(msg in fingerprint[1] for msg in (0x1A0, 0xC2)):  # Bremse_1, Lenkwinkel_1
        ret.networkLocation = NetworkLocation.gateway
      else:
        ret.networkLocation = NetworkLocation.fwdCamera

      # The PQ port is in dashcam-only mode due to a fixed six-minute maximum timer on HCA steering. An unsupported
      # EPS flash update to work around this timer, and enable steering down to zero, is available from:
      #   https://github.com/pd0wm/pq-flasher
      # It is documented in a four-part blog series:
      #   https://blog.willemmelching.nl/carhacking/2022/01/02/vw-part1/
      # Panda ALLOW_DEBUG firmware required.
      #
      # Caddy, Jetta MK6, Passat NMS, and Sharan with PQ platform support steering from 0 m/s
      # after applying the EPS flash update, so dashcamOnly is disabled for these models.
      # ret.dashcamOnly = True  # Disabled for PQ cars with steer from 0 support

    else:
      # Set global MQB parameters
      safety_configs = [get_safety_config(structs.CarParams.SafetyModel.volkswagen)]
      ret.enableBsm = 0x30F in fingerprint[0]  # SWA_01

      if 0xAD in fingerprint[0] or docs:  # Getriebe_11
        ret.transmissionType = TransmissionType.automatic
      elif 0x187 in fingerprint[0]:  # Motor_EV_01
        ret.transmissionType = TransmissionType.direct
      else:
        ret.transmissionType = TransmissionType.manual

      if any(msg in fingerprint[1] for msg in (0x40, 0x86, 0xB2, 0xFD)):  # Airbag_01, LWI_01, ESP_19, ESP_21
        ret.networkLocation = NetworkLocation.gateway
      else:
        ret.networkLocation = NetworkLocation.gateway

      if 0x126 in fingerprint[2]:  # HCA_01
        ret.flags |= VolkswagenFlags.STOCK_HCA_PRESENT.value
      if 0x6B8 in fingerprint[0]:  # Kombi_03
        ret.flags |= VolkswagenFlags.KOMBI_PRESENT.value

    # Global lateral tuning defaults, can be overridden per-vehicle

    ret.steerLimitTimer = 0.4
    if ret.flags & VolkswagenFlags.PQ:
      ret.steerActuatorDelay = 0.2
      CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)
    else:
      ret.steerActuatorDelay = 0.1
      ret.lateralTuning.pid.kpBP = [0.]
      ret.lateralTuning.pid.kiBP = [0.]
      ret.lateralTuning.pid.kf = 0.00006
      ret.lateralTuning.pid.kpV = [0.6]
      ret.lateralTuning.pid.kiV = [0.2]

    # Global longitudinal tuning defaults, can be overridden per-vehicle

    ret.alphaLongitudinalAvailable = ret.networkLocation == NetworkLocation.gateway or docs
    if alpha_long:
      # Proof-of-concept, prep for E2E only. No radar points available. Panda ALLOW_DEBUG firmware required.
      ret.openpilotLongitudinalControl = True
      safety_configs[0].safetyParam |= VolkswagenSafetyFlags.LONG_CONTROL.value
      if ret.transmissionType == TransmissionType.manual:
        ret.minEnableSpeed = 4.5

    ret.pcmCruise = not ret.openpilotLongitudinalControl
    ret.stopAccel = -0.55
    if ret.flags & VolkswagenFlags.PQ and ret.openpilotLongitudinalControl:
      # As the stock ACC radar on this car: it holds a stop with -2.0 m/s2, and the car follows a braking
      # request about 0.4 s later (18.12 drives, ACS_Sollbeschl against BR8_Istbeschl).
      ret.stopAccel = -2.0
      ret.longitudinalActuatorDelay = 0.4
    ret.vEgoStarting = 0.1
    ret.vEgoStopping = 0.5
    ret.autoResumeSng = ret.minEnableSpeed == -1

    CAN = CanBus(fingerprint=fingerprint)
    if CAN.pt >= 4:
      safety_configs.insert(0, get_safety_config(structs.CarParams.SafetyModel.noOutput))
    ret.safetyConfigs = safety_configs

    return ret

  @staticmethod
  def _get_params_sp(stock_cp: structs.CarParams, ret: structs.CarParamsSP, candidate, fingerprint: dict[int, dict[int, int]],
                     car_fw: list[structs.CarParams.CarFw], alpha_long: bool, is_release_sp: bool, docs: bool) -> structs.CarParamsSP:
    ret.intelligentCruiseButtonManagementAvailable = True

    return ret
