"""The "Logs to server" switch (LogPushMode): off / logs / logs + video, readable without the key in params_pyx.so."""
import importlib.util
import os
import re
from pathlib import Path

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from openpilot.sunnypilot.diag import logpush_mode

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ui_params", ROOT / "system/manager/ui_params.py")
ui_params = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui_params)


class FakeParams:
  def __init__(self, d):
    self.d = d

  def get_param_path(self, key=""):
    return os.path.join(self.d, key)


def test_missing_or_broken_value_means_logs(tmp_path):
  p = FakeParams(str(tmp_path))
  assert logpush_mode.read_mode(p) == logpush_mode.LOGS
  for raw in (b"", b"x", b"7", b"-1"):
    (tmp_path / "LogPushMode").write_bytes(raw)
    assert logpush_mode.read_mode(p) == logpush_mode.LOGS
  for raw, mode in ((b"0", 0), (b"1", 1), (b"2", 2), (b"2\n", 2)):
    (tmp_path / "LogPushMode").write_bytes(raw)
    assert logpush_mode.read_mode(p) == mode
  assert logpush_mode.video_enabled(p)


def test_default_is_written_once_and_never_overrides_the_owner(tmp_path):
  p = FakeParams(str(tmp_path))
  logpush_mode.ensure_default(p)
  assert (tmp_path / "LogPushMode").read_bytes() == b"1"   # UI shows "Logs", not its first button "Off"
  (tmp_path / "LogPushMode").write_bytes(b"0")
  logpush_mode.ensure_default(p)
  assert (tmp_path / "LogPushMode").read_bytes() == b"0"
  assert not list(tmp_path.glob("*.tmp_logpush"))


def test_switch_survives_param_clean_ups():
  assert "LogPushMode" in ui_params.UI_ONLY_PARAMS
  src = (ROOT / "system/manager/manager.py").read_text(encoding="utf-8")
  assert src.index("logpush_mode.ensure_default(params)") > src.index("CLEAR_ON_IGNITION_ON")


def test_video_encoder_runs_only_in_video_mode_while_driving():
  src = (ROOT / "system/manager/process_config.py").read_text(encoding="utf-8")
  assert re.search(r'^  NativeProcess\("encoderd", "system/loggerd", \["\./encoderd"\], and_\(only_onroad, record_video\)\),',
                   src, re.M)
  assert "return video_enabled(params)" in src


def test_ui_switch_uses_the_same_key_and_order():
  cc = (ROOT / "selfdrive/ui/sunnypilot/qt/offroad/settings/connect_panel.h").read_text(encoding="utf-8")   # comma Connect section
  assert re.search(r'ButtonParamControlSP\("LogPushMode".*?\{T\("Off"\), T\("Logs"\), T\("Logs \+ video"\)\}', cc, re.S)
  ts = (ROOT / "selfdrive/ui/translations/main_ru.ts").read_text(encoding="utf-8")
  for src, ru in (("Logs to server", "Логи на сервер"), ("Off", "Выкл"), ("Logs", "Логи"), ("Logs + video", "Логи + видео")):
    assert f"<source>{src}</source><translation>{ru}</translation>" in ts
