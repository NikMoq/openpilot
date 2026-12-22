"""The sidebar temperature mode must survive boot and ignition param clean-ups (17.12.2026 report)."""
import importlib.util
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ui_params", ROOT / "system/manager/ui_params.py")
ui_params = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui_params)


class FakeParams:
  """Like Params.clearAll(): deletes every file that is not a known key."""
  KNOWN = {"IsOnroad"}

  def __init__(self, d):
    self.d = d

  def get_param_path(self, key=""):
    return os.path.join(self.d, key)

  def clear_all(self, flag):
    for name in os.listdir(self.d):
      if name not in self.KNOWN:
        os.unlink(os.path.join(self.d, name))


def test_unknown_ui_setting_is_kept_and_other_unknown_files_still_go(tmp_path):
  (tmp_path / "SidebarTemperatureMode").write_bytes(b"4")
  (tmp_path / "IsOnroad").write_bytes(b"1")
  (tmp_path / "SomeStaleKey").write_bytes(b"x")
  ui_params.clear_all_keeping_ui_params(FakeParams(str(tmp_path)), 0)
  assert (tmp_path / "SidebarTemperatureMode").read_bytes() == b"4"
  assert not (tmp_path / "SomeStaleKey").exists()
  assert not list(tmp_path.glob("*.keep"))


def test_absent_ui_setting_stays_absent(tmp_path):
  ui_params.clear_all_keeping_ui_params(FakeParams(str(tmp_path)), 0)
  assert not (tmp_path / "SidebarTemperatureMode").exists()


def test_every_manager_clean_up_keeps_ui_settings_and_keys_are_really_unknown():
  src = (ROOT / "system/manager/manager.py").read_text(encoding="utf-8")
  assert "params.clear_all(" not in src
  assert len(re.findall(r"clear_all_keeping_ui_params\(params, ParamKeyFlag\.", src)) >= 8
  keys_h = (ROOT / "common/params_keys.h").read_text(encoding="utf-8")
  for key in ui_params.UI_ONLY_PARAMS:
    assert f'"{key}"' not in keys_h, f"{key} is now a real key: drop it from UI_ONLY_PARAMS"


@pytest.mark.parametrize("encode", [str, str.encode])  # the real all_keys() gives bytes
def test_start_does_not_order_a_model_download(encode):
  """22.12.2026: every boot ordered model 0 (LAv2) and replaced the chosen one."""
  store = {"SidebarX": None, "Kept": 7, "NoDefault": None, "ModelManager_DownloadIndex": None}
  defaults = {"SidebarX": 1, "Kept": 0, "ModelManager_DownloadIndex": 0}
  name = lambda k: k.decode() if isinstance(k, bytes) else k  # noqa: E731
  params = SimpleNamespace(all_keys=lambda: [encode(k) for k in store], get_default_value=lambda k: defaults.get(name(k)),
                           get=lambda k: store[name(k)], put=lambda k, v: store.__setitem__(name(k), v))
  ui_params.write_defaults(params)
  assert store == {"SidebarX": 1, "Kept": 7, "NoDefault": None, "ModelManager_DownloadIndex": None}
  src = (ROOT / "system/manager/manager.py").read_text(encoding="utf-8")
  assert "write_defaults(params)" in src and "get_default_value" not in src
