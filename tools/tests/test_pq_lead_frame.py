"""PQ lead target frame for the stock ACC radar: layout, freshness, 20 Hz, bus, and the radarState freshness flag."""
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from cereal import custom, log
from opendbc.sunnypilot.car.volkswagen import pq_lead_frame as plf
from opendbc.sunnypilot.car.volkswagen.pq_lead_frame import PQLeadFrame, encode_lead_frame

NOW = 10_000_000_000
ROOT = Path(__file__).resolve().parents[2]


def load_controls_ext():
  """controlsd_ext.py itself, with stubs for the device-only modules it imports."""
  stubs = {
    "cereal.messaging": ModuleType("cereal.messaging"),
    "openpilot": ModuleType("openpilot"),
    "openpilot.common": ModuleType("openpilot.common"),
    "openpilot.common.params": ModuleType("openpilot.common.params"),
    "openpilot.common.swaglog": ModuleType("openpilot.common.swaglog"),
    "openpilot.sunnypilot.selfdrive.controls.lib.blinker_pause_lateral":
      ModuleType("openpilot.sunnypilot.selfdrive.controls.lib.blinker_pause_lateral"),
  }
  stubs["cereal.messaging"].SubMaster = stubs["cereal.messaging"].PubMaster = object
  stubs["openpilot.common.params"].Params = object
  stubs["openpilot.common.swaglog"].cloudlog = None
  stubs["openpilot.sunnypilot.selfdrive.controls.lib.blinker_pause_lateral"].BlinkerPauseLateral = object
  saved = {k: sys.modules.get(k) for k in stubs}
  sys.modules.update(stubs)
  try:
    spec = importlib.util.spec_from_file_location("controlsd_ext_under_test",
                                                  ROOT / "sunnypilot/selfdrive/controls/controlsd_ext.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
  finally:
    for k, v in saved.items():
      if v is None:
        sys.modules.pop(k, None)
      else:
        sys.modules[k] = v
  return module.ControlsExt


def lead(status=True, dRel=42.0, vLead=13.9, yRel=-0.6, modelProb=0.8):
  return SimpleNamespace(status=status, dRel=dRel, vLead=vLead, yRel=yRel, modelProb=modelProb)


def cc_sp(ld=None, valid=True, age_ns=50_000_000):
  return SimpleNamespace(leadOne=ld or lead(), leadValid=valid, icbm_input_timestamp_ns=NOW - age_ns)


def checksum_ok(dat):
  return dat[3] >> 1 == (dat[0] + dat[1] + (dat[2] & 0xFE)) & 0x7F


def test_layout_of_a_moving_lead():
  dat = encode_lead_frame(5, True, lead())
  assert len(dat) == 4
  assert dat[0] == 0x05 | 0x10 | 0x40
  assert dat[1] == 84                                        # 42.0 m / 0.5
  assert (dat[2] >> 1) & 0x0F == 12                          # 0.8 * 15
  assert dat[2] >> 5 == 2                                    # |-0.6 m| / 0.25 -> 2
  assert dat[2] & 1 == 0 and dat[3] & 1 == 0 and checksum_ok(dat)


def test_light_bits_are_copied_and_outside_the_sum():
  a = encode_lead_frame(3, True, lead(), (1, 1))
  b = encode_lead_frame(3, True, lead(), (0, 0))
  assert a[2] == b[2] | 1 and a[3] == b[3] | 1 and a[:2] == b[:2]
  assert checksum_ok(a) and checksum_ok(b)
  assert encode_lead_frame(3, False, None, (1, 0))[2] == 1    # copied with no lead too


def test_stationary_lead_and_offset_sides():
  dat = encode_lead_frame(0, True, lead(dRel=80.0, vLead=0.3, yRel=1.0))
  assert dat[0] & 0x30 == 0x30 and dat[1] == 160 and dat[2] >> 5 == 4
  assert encode_lead_frame(0, True, lead(vLead=-0.4))[0] & 0x20   # |vLead| < 0.5
  assert not encode_lead_frame(0, True, lead(vLead=0.5))[0] & 0x20


def test_limits_stop_at_the_edge():
  dat = encode_lead_frame(0, True, lead(dRel=127.0, yRel=-1.75, modelProb=1.5))
  assert dat[1] == 254 and dat[2] >> 5 == 7 and (dat[2] >> 1) & 15 == 15
  dat = encode_lead_frame(0, True, lead(dRel=127.3, yRel=9.0))
  assert dat[1] == 255 and dat[2] >> 5 == 7                  # farther than 127 m
  dat = encode_lead_frame(0, True, lead(dRel=-1.0, yRel=0.0, modelProb=-0.1))
  assert dat[1] == 0 and dat[2] == 0
  assert all(checksum_ok(encode_lead_frame(c, True, lead(dRel=d))) for c in range(16) for d in (0, 50, 126.9, 500))


def test_no_lead_or_not_ok_zeroes_the_target_fields():
  dat = encode_lead_frame(7, True, lead(status=False))
  assert dat[:3] == bytes([0x47, 0, 0]) and checksum_ok(dat)
  dat = encode_lead_frame(7, False, lead())
  assert dat[:3] == bytes([0x07, 0, 0]) and checksum_ok(dat)


def test_disabled_without_an_id():
  sender = PQLeadFrame(None, 2)
  assert all(sender.update(f, NOW, cc_sp()) == [] for f in range(20))
  with pytest.raises(ValueError):
    PQLeadFrame(0x800, 2)


def test_20hz_on_the_given_bus_with_a_gapless_counter():
  sender = PQLeadFrame(0x631, 2)
  sent = []
  for frame in range(200):                                   # 2 s of the 100 Hz controls loop
    sent += [(frame, m) for m in sender.update(frame, NOW, cc_sp(), (0, 1))]
  assert [f for f, _ in sent] == list(range(0, 200, 5))
  assert all(m.address == 0x631 and m.src == 2 and len(m.dat) == 4 and checksum_ok(m.dat) and m.dat[3] & 1
             for _, m in sent)
  assert [m.dat[0] & 0x0F for _, m in sent] == [i % 16 for i in range(40)]


def test_ok_needs_fresh_and_valid_lead_data():
  sender = PQLeadFrame(0x631, 2)
  assert sender.update(0, NOW, cc_sp())[0].dat[0] & 0x50 == 0x50
  assert sender.update(0, NOW, cc_sp(age_ns=210_000_000))[0].dat[0] & 0x50 == 0
  assert sender.update(0, NOW, cc_sp(valid=False))[0].dat[0] & 0x50 == 0
  stale = SimpleNamespace(leadOne=lead(), leadValid=True, icbm_input_timestamp_ns=0)
  assert sender.update(0, NOW, stale)[0].dat[0] & 0x50 == 0


def test_controlsd_marks_radar_state_freshness():
  ControlsExt = load_controls_ext()
  radar = log.Event.new_message(radarState={"leadOne": {"dRel": 30.0, "status": True}}).radarState
  sdsp = custom.SelfdriveStateSP.new_message()
  fake = SimpleNamespace(get_lead_data=ControlsExt.get_lead_data, LEAD_MAX_AGE_FRAMES=ControlsExt.LEAD_MAX_AGE_FRAMES)

  class SM(dict):
    pass

  def state(valid, frame, recv_frame):
    sm = SM(radarState=radar, selfdriveStateSP=sdsp)
    sm.valid, sm.frame, sm.recv_frame = {'radarState': valid}, frame, {'radarState': recv_frame}
    return ControlsExt.state_control_ext(fake, sm)

  assert state(True, 120, 100).leadValid
  assert state(True, 120, 100).leadOne.dRel == 30.0
  assert not state(True, 121, 100).leadValid       # 210 ms
  assert not state(False, 101, 100).leadValid
  assert not state(True, 5, 0).leadValid           # never received




def test_frame_id_is_the_agreed_mlicht_2():
  assert plf.PQ_LEAD_FRAME_ADDR == 0x631


def test_native_mlicht_2_bits_are_parsed_and_never_invalidate_can():
  from opendbc.can import CANPacker, CANParser
  parser = CANParser("vw_pq", [("mLicht_2", float("nan"))], 0)
  packer = CANPacker("vw_pq")
  parser.update([(1_000_000, [])])
  assert parser.can_valid                                    # nothing seen yet: still valid
  assert (parser.vl["mLicht_2"]["mLicht_2_B2_0"], parser.vl["mLicht_2"]["mLicht_2_B3_0"]) == (0, 0)
  parser.update([(2_000_000, [(0x631, bytes.fromhex("00000181"), 0)])])
  assert (parser.vl["mLicht_2"]["mLicht_2_B2_0"], parser.vl["mLicht_2"]["mLicht_2_B3_0"]) == (1, 1)
  assert packer.make_can_msg("mLicht_2", 0, {"mLicht_2_B3_0": 1})[1] == bytes.fromhex("00000001")
