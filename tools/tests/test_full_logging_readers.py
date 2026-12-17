"""Full logging must not overflow carState's msgq reader slots (NUM_READERS 15)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_loggerd_runs_and_video_encoder_is_off():
  src = (ROOT / "system/manager/process_config.py").read_text(encoding="utf-8")
  assert re.search(r'^  NativeProcess\("loggerd", "system/loggerd", \["\./loggerd"\], logging\),', src, re.M)
  assert re.search(r'^  #NativeProcess\("encoderd", "system/loggerd", \["\./encoderd"\], only_onroad\),', src, re.M)


def test_feedbackd_does_not_take_a_carstate_reader_slot():
  src = (ROOT / "selfdrive/ui/feedback/feedbackd.py").read_text(encoding="utf-8")
  sub = re.search(r"SubMaster\(\[([^\]]*)\]\)", src).group(1)
  assert "carState" not in sub
  # The only carState use left is the disabled LKAS-button branch.
  assert "if False and sm.updated['carState']" in src
