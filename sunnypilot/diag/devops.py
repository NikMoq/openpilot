"""Remote development helpers: live snapshot, guarded update to a branch, rollback.

Update/rollback only move the git checkout of the shipped prebuilt tree and
optionally reboot; they never run while openpilot is engaged, and need an
explicit --parked confirmation while the car is onroad (ignition on).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from openpilot.sunnypilot.diag import bundle
from openpilot.sunnypilot.diag.config import atomic_write, diag_root, ensure_dirs
from openpilot.sunnypilot.diag.git_proxy import git_env
from openpilot.sunnypilot.diag.session import audit

_BRANCH = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")


class GuardError(RuntimeError):
  pass


def openpilot_dir() -> Path:
  return Path(os.environ.get("DIAG_OPENPILOT_DIR", "/data/openpilot"))


def run_git(args, cwd: Path, timeout: float = 120) -> str:
  result = subprocess.run(["git", *args], cwd=cwd, env=git_env(), capture_output=True, text=True, timeout=timeout)
  if result.returncode != 0:
    raise GuardError(f"git {args[0]} failed: {result.stderr.strip()[-300:]}")
  return result.stdout.strip()


def drive_state(params_dir: Path | None = None) -> dict:
  values = bundle.read_params(("IsOnroad", "IsEngaged"), params_dir)
  return {"onroad": values.get("IsOnroad") == "1", "engaged": values.get("IsEngaged") == "1"}


def check_safe_to_restart(parked: bool, params_dir: Path | None = None) -> dict:
  state = drive_state(params_dir)
  if state["engaged"]:
    raise GuardError("openpilot активен: обновление запрещено, сначала отключите и остановитесь")
  if state["onroad"] and not parked:
    raise GuardError("машина в режиме onroad: остановитесь и повторите с --parked (или заглушите двигатель)")
  return state


def live_snapshot(proc: Path = Path("/proc"), params_dir: Path | None = None, root: Path | None = None) -> dict:
  root = root or diag_root()
  memory = {}
  for line in (bundle._read(proc / "meminfo", 8192) or "").splitlines():
    key, _, value = line.partition(":")
    if key in ("MemTotal", "MemAvailable"):
      memory[key] = value.strip()
  try:
    status = json.loads((root / "status.json").read_text())
  except (OSError, ValueError):
    status = None
  return {"memory": memory, "drive": drive_state(params_dir), "top_processes": bundle.top_processes(proc, 8),
          "params": bundle.read_params(directory=params_dir), "channel": status,
          "loadavg": (bundle._read(proc / "loadavg", 128) or "").strip()}


def update(branch: str, *, parked: bool = False, reboot: bool = False, root: Path | None = None,
           repo: Path | None = None, params_dir: Path | None = None, git=run_git, rebooter=None) -> dict:
  if not _BRANCH.match(branch) or ".." in branch:
    raise GuardError("недопустимое имя ветки")
  check_safe_to_restart(parked, params_dir)
  root, repo = ensure_dirs(root), repo or openpilot_dir()
  if git(["status", "--porcelain", "--untracked-files=no"], repo):
    raise GuardError("в /data/openpilot есть незакоммиченные изменения: обновление отменено")
  previous = {"commit": git(["rev-parse", "HEAD"], repo), "branch": git(["rev-parse", "--abbrev-ref", "HEAD"], repo),
              "saved_at": time.time()}  # noqa: TID251 -- persisted metadata uses Unix time
  git(["fetch", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], repo, timeout=600)
  atomic_write(root / "last_good.json", json.dumps(previous).encode())
  git(["checkout", "-f", "-B", branch, f"refs/remotes/origin/{branch}"], repo)
  commit = git(["rev-parse", "HEAD"], repo)
  audit("update", root=root, branch=branch, commit=commit, previous=previous["commit"], reboot=reboot)
  if reboot:
    (rebooter or _reboot)()
  return {"branch": branch, "commit": commit, "previous": previous}


def rollback(*, parked: bool = False, reboot: bool = False, root: Path | None = None, repo: Path | None = None,
             params_dir: Path | None = None, git=run_git, rebooter=None) -> dict:
  check_safe_to_restart(parked, params_dir)
  root, repo = root or diag_root(), repo or openpilot_dir()
  try:
    previous = json.loads((root / "last_good.json").read_text())
    commit, branch = previous["commit"], previous["branch"]
  except (OSError, ValueError, KeyError, TypeError):
    raise GuardError("нет сохранённого коммита для отката") from None
  if not re.fullmatch(r"[0-9a-f]{40}", str(commit)) or not _BRANCH.match(str(branch)):
    raise GuardError("повреждён last_good.json")
  git(["checkout", "-f", "-B", branch, commit], repo)
  audit("rollback", root=root, branch=branch, commit=commit, reboot=reboot)
  if reboot:
    (rebooter or _reboot)()
  return {"branch": branch, "commit": commit}


def _reboot() -> None:
  command = ["reboot"] if os.geteuid() == 0 else ["sudo", "-n", "reboot"]
  subprocess.run(command, check=True, timeout=30)
