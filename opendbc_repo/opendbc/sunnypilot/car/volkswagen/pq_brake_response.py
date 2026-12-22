"""Braking request of openpilot longitudinal on the PQ35 Caddy, corrected for what the car delivers.

22.12.2026 road logs: above 40 km/h the car brakes with 0.80-0.83 of the request (-0.38 -> -0.31, -0.60 -> -0.48,
-0.92 -> -0.77, -1.30 -> -1.08, -1.60 -> -1.30), below 40 km/h nearly all of it. The planner runs open loop, so the
missing part was never made up for. Acceleration and the standstill hold are left alone.
"""
import numpy as np

GAIN_BP = [30. / 3.6, 50. / 3.6]
GAIN_V = [1., 1.2]


def compensate_brake(accel: float, v_ego: float) -> float:
  return accel * float(np.interp(v_ego, GAIN_BP, GAIN_V)) if accel < 0. else accel
