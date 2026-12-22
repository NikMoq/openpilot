"""Low-speed steering torque ceiling for the 10 Nm PQ rack.

Near standstill the lateral controller asks for full torque, and with the driver's hands off the wheel nothing holds
it back: at 1-3 km/h the wheel was spun at 850 deg/s and the EPS faulted until the next ignition cycle.
The ceiling only lowers the request; the driver, rate and Panda limits stay as they are.
"""
import numpy as np

KPH = 1 / 3.6

TORQUE_BP = [3. * KPH, 10. * KPH, 20. * KPH]
TORQUE_V = [250., 400., 1000.]     # cNm; ordinary slow turns need up to 3.4 Nm at 5-10 km/h

RATE_BP = [200., 400.]             # deg/s, wheel already turning the way the torque pushes it
RATE_V = [1., 0.]
RATE_FADE_SPEED_BP = [15. * KPH, 20. * KPH]


def low_speed_torque_ceiling(v_ego: float, rate_with_torque: float) -> float:
  if v_ego >= TORQUE_BP[-1]:
    return TORQUE_V[-1]
  fade = float(np.interp(rate_with_torque, RATE_BP, RATE_V))
  # no step at the upper edge: the fade goes away between 15 and 20 km/h
  fade = float(np.interp(v_ego, RATE_FADE_SPEED_BP, [fade, 1.]))
  return float(np.interp(v_ego, TORQUE_BP, TORQUE_V)) * fade


def limit_low_speed_torque(torque: int, v_ego: float, steering_rate_deg: float) -> int:
  rate_with_torque = steering_rate_deg if torque > 0 else -steering_rate_deg
  ceiling = int(low_speed_torque_ceiling(v_ego, rate_with_torque))
  return max(-ceiling, min(torque, ceiling))
