"""openpilot comes back together with the stock ACC after the driver braked a standing car (VW PQ, stock radar).

On the move the engine drops the cruise on the brake and nothing changes here: openpilot ends and needs a new engagement.
At a standstill the engine and the radar keep the cruise active and drive off by themselves once the brake is released,
so openpilot, which every brake press ends, is enabled again on that release. The Panda decides: it allows controls again
by the same rule (exact_icbm.c, stand_brake_resume), and without its permission nothing happens.
"""
from openpilot.common.realtime import DT_CTRL
from opendbc.car.volkswagen.values import VolkswagenFlags

PANDA_WAIT_S = 0.5   # pandaStates come at 10 Hz


class StockAccFollow:
  def __init__(self, CP):
    self.available = bool(CP.brand == "volkswagen" and CP.flags & VolkswagenFlags.PQ and CP.pcmCruise)
    self.held = False
    self.wait = 0

  def update(self, CS, enabled: bool, panda_allows: bool) -> bool:
    """True once: enable openpilot now."""
    if not self.available or not CS.canValid or not CS.cruiseState.enabled:
      self.held = False
    elif CS.brakePressed:
      self.held = CS.standstill and (self.held or enabled)
      self.wait = int(PANDA_WAIT_S / DT_CTRL)
    elif self.held:
      self.wait -= 1
      resume = panda_allows and not enabled
      self.held = not enabled and not resume and self.wait > 0
      return resume
    return False
