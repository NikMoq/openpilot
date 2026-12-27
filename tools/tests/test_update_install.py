"""A downloaded update must be installed at the next start: the real launch_chffrplus.sh, git and download bridge.

27.12.2026: diagd removed its proxy from .git/config while shutting down, two seconds after the update was ready; the
launcher then took the checkout for a modified one, skipped the update, and the device offered it again."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from test_remote_diag_transports import FakeBridge, egress, egress_config, root  # noqa: F401  (sets up the package paths)
from openpilot.sunnypilot.diag import git_proxy

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("git") is None or shutil.which("bash") is None, reason="needs git and bash")
PROXY = "socks5h://127.0.0.1:1088"


def git(*args, cwd, env=None):
  return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def device(tmp_path):
  """/data with version 1 installed and version 2 downloaded and finalized."""
  data = tmp_path / "data"
  op, staging = data / "openpilot", data / "safe_staging"
  (op / "system/manager").mkdir(parents=True)
  staging.mkdir()
  launcher = (ROOT / "launch_chffrplus.sh").read_text().replace("\r\n", "\n").replace("/data/", f"{data}/")
  (op / "launch_chffrplus.sh").write_text(launcher)
  (op / "launch_env.sh").write_text(f'export AGNOS_VERSION=x\nexport STAGING_ROOT="{staging}"\n')
  (op / "system/manager/manager.py").write_text("#!/bin/sh\nkill $PPID\n")   # the launcher waits forever after it
  (op / "prebuilt").touch()
  for script in ("launch_chffrplus.sh", "system/manager/manager.py"):
    (op / script).chmod(0o755)
  git("init", "-q", cwd=op)
  git("config", "user.email", "t@t", cwd=op)
  git("config", "user.name", "t", cwd=op)
  (op / "version").write_text("1")
  git("add", "-A", cwd=op)
  git("commit", "-qm", "1", cwd=op)
  time.sleep(0.02)
  (op / ".overlay_init").touch()
  shutil.copytree(op, staging / "finalized", symlinks=True)
  (staging / "finalized/version").write_text("2")
  (staging / "finalized/.overlay_consistent").touch()
  time.sleep(0.02)
  return op


def start(op):
  """Power on; returns the version that runs."""
  subprocess.run(["bash", str(op / "launch_chffrplus.sh")], cwd=op, capture_output=True, timeout=20)
  return (op / "version").read_text()


def bridge_manager(root):  # noqa: F811
  config = egress_config({"updates": "bridge", "osm": "bridge"}, root)
  return egress.EgressManager(config, root, helper_factory=lambda *a: FakeBridge(up=True))


def seen_proxy(op, root):  # noqa: F811
  return subprocess.run(["git", "config", git_proxy.GIT_KEY], cwd=op, env=git_proxy.git_env(root), capture_output=True, text=True).stdout.strip()


def test_launcher_refuses_a_checkout_whose_git_directory_changed(device):
  git("config", "--local", git_proxy.GIT_KEY, PROXY, cwd=device)     # what diagd did
  assert start(device) == "1"


@pytest.mark.parametrize("ending", ["reboot", "bridge started and reboot"])
def test_update_is_installed_although_the_bridge_changes_routes(device, root, monkeypatch, ending):  # noqa: F811
  monkeypatch.setenv("DIAG_OPENPILOT_DIR", str(device))
  manager = bridge_manager(root)
  if ending == "reboot":
    manager._applied["updates"] = "bridge"
  else:
    manager.step()
    assert seen_proxy(device, root) == PROXY
  manager.stop()
  assert seen_proxy(device, root) == ""
  assert start(device) == "2"


def test_proxy_reaches_git_only_for_github_and_keeps_other_environment_config(device, root, monkeypatch):  # noqa: F811
  monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
  monkeypatch.setenv("GIT_CONFIG_KEY_0", "test.key")
  monkeypatch.setenv("GIT_CONFIG_VALUE_0", "kept")
  assert seen_proxy(device, root) == ""                               # no file yet: git ignores the include
  bridge_manager(root).step()
  env = git_proxy.git_env(root)
  assert git("config", "--get-urlmatch", "http.proxy", "https://github.com/NikMoq/openpilot.git", cwd=device, env=env) == PROXY
  assert subprocess.run(["git", "config", "--get-urlmatch", "http.proxy", "https://example.com/"], cwd=device, env=env).returncode == 1
  assert git("config", "test.key", cwd=device, env=env) == "kept"
  assert "GIT_CONFIG_KEY_1" not in os.environ


def test_proxy_of_an_earlier_version_is_removed_once(device):
  git("config", "--local", git_proxy.GIT_KEY, PROXY, cwd=device)
  assert git_proxy.drop_legacy_proxy(device)
  before = (device / ".git").stat().st_mtime_ns
  time.sleep(0.02)
  assert not git_proxy.drop_legacy_proxy(device)
  assert (device / ".git").stat().st_mtime_ns == before               # nothing to remove: .git is not touched
