"""openpilot comes back with the stock ACC after a brake press at a standstill (selfdrived side)."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[2]
PQ = 2


@pytest.fixture
def cls(monkeypatch):
  for name, attrs in (("openpilot", {}), ("openpilot.common", {}), ("openpilot.common.realtime", {"DT_CTRL": 0.01}), ("opendbc", {}), ("opendbc.car", {}),
                      ("opendbc.car.volkswagen", {}), ("opendbc.car.volkswagen.values", {"VolkswagenFlags": NS(PQ=PQ)})):
    module = ModuleType(name)
    module.__dict__.update(attrs)
    monkeypatch.setitem(sys.modules, name, module)
  spec = importlib.util.spec_from_file_location("stock_acc_follow", ROOT / "sunnypilot/selfdrive/selfdrived/stock_acc_follow.py")
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module.StockAccFollow


class Drive:
  """selfdrived in short: a brake press ends openpilot, the returned True enables it."""
  def __init__(self, cls, **cp):
    self.f = cls(NS(**{"brand": "volkswagen", "flags": PQ, "pcmCruise": True, **cp}))
    self.enabled, self.prev = True, False

  def run(self, frames, brake=False, cruise=True, standstill=True, panda=True, can=True):
    count = 0
    for _ in range(frames):
      CS = NS(canValid=can, brakePressed=brake, standstill=standstill, cruiseState=NS(enabled=cruise))
      resume = self.f.update(CS, self.enabled, panda)
      if not cruise or brake and (not self.prev or not standstill):
        self.enabled = False
      elif resume:
        self.enabled = True
      count += resume
      self.prev = brake
    return count


def test_comes_back_on_release_and_only_once(cls):
  d = Drive(cls)
  for _ in range(3):
    assert d.run(500, brake=True) == 0 and not d.enabled
    assert d.run(300) == 1 and d.enabled


def test_short_tap(cls):
  d = Drive(cls)
  d.run(1, brake=True)
  assert d.run(5) == 1 and d.enabled


def test_waits_for_the_panda_and_gives_up(cls):
  d = Drive(cls)
  d.run(100, brake=True, panda=False)
  assert d.run(10, panda=False) == 0
  assert d.run(5, panda=True) == 1
  d.run(100, brake=True, panda=False)
  assert d.run(100, panda=False) == 0
  assert d.run(500, panda=True) == 0 and not d.enabled


def test_drives_off_before_the_panda_state_arrives(cls):
  d = Drive(cls)
  d.run(100, brake=True)
  d.run(5, panda=False)
  assert d.run(20, standstill=False) == 1


@pytest.mark.parametrize("case", ["cruise dropped", "moved", "can lost", "was off", "brake on the move"])
def test_stays_off(cls, case):
  d = Drive(cls)
  d.enabled = case != "was off"
  d.run(5, brake=True, standstill=case != "brake on the move")
  d.run(5, brake=True, cruise=case != "cruise dropped", standstill=case != "moved", can=case != "can lost")
  d.run(5, brake=True)
  assert d.run(300) == 0 and not d.enabled


@pytest.mark.parametrize("cp", [{"pcmCruise": False}, {"flags": 0}, {"brand": "toyota"}])
def test_other_cars_and_openpilot_longitudinal_unchanged(cls, cp):
  d = Drive(cls, **cp)
  d.run(100, brake=True)
  assert d.run(300) == 0
