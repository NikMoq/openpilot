"""The bridge proxy for git, kept outside the openpilot checkout.

launch_chffrplus.sh installs a downloaded update only while nothing in /data/openpilot/.git is newer than
.overlay_init. diagd used to write the proxy into .git/config and to take it out again when it stopped, that is at
every reboot: the finished update was refused as "has been modified", thrown away and offered again (27.12.2026).
So the proxy lives in a git config file of its own, and our git calls include it through the environment.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from openpilot.sunnypilot.diag.config import atomic_write, diag_root

GIT_KEY = "http.https://github.com/.proxy"


def git_config_path(root: Path | None = None) -> Path:
  return (root or diag_root()) / "egress" / "git.config"


def set_proxy(root: Path, url: str | None) -> None:
  text = "" if url is None else f'[http "https://github.com/"]\n\tproxy = {url}\n'
  atomic_write(git_config_path(root), text.encode(), 0o644)


def git_env(root: Path | None = None) -> dict[str, str]:
  """Environment for a git call. Git reads the file at each call and ignores it while it does not exist."""
  env = dict(os.environ)
  count = int(env.get("GIT_CONFIG_COUNT") or 0)
  env[f"GIT_CONFIG_KEY_{count}"], env[f"GIT_CONFIG_VALUE_{count}"] = "include.path", str(git_config_path(root))
  env["GIT_CONFIG_COUNT"] = str(count + 1)
  return env


def drop_legacy_proxy(repo: Path) -> bool:
  """Remove the proxy that earlier versions left in the checkout. Writes to .git only if it is there."""
  def config(*args):
    return subprocess.run(["git", "config", "--local", *args, GIT_KEY], cwd=repo, capture_output=True, timeout=10).returncode
  if config("--get-all") != 0:
    return False
  return config("--unset-all") == 0
