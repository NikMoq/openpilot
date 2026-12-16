"""Bounded, redacted diagnostic bundle (tar.gz) for remote troubleshooting.

Only allowlisted sources are read. Private provider state (Yandex key, Waze
guest credentials, tokens) is never opened; text is additionally scrubbed of
token-like values. Params are read as plain files, without native bindings.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tarfile
import time
from pathlib import Path

from openpilot.sunnypilot.diag.config import diag_root, ensure_dirs

MAX_LOG_BYTES = 256 * 1024
MAX_BUNDLES = 5
TOP_PROCESSES = 20
PARAM_KEYS = (
  "Version", "GitBranch", "GitCommit", "SshEnabled", "SunnylinkEnabled",
  "SpeedCameraWazeStatus", "SpeedCameraWazeError", "SpeedCameraWazeCount", "SpeedCameraWazeUpdatedAt",
  "SpeedCameraYandexStatus", "SpeedCameraYandexError", "SpeedCameraYandexCount", "SpeedCameraYandexUpdatedAt",
  "SpeedCameraRoadGraphStatus",
)
_SECRET_PREFIX = r"(?i)(authorization:\s*bearer\s+|bearer\s+|(?:api[_-]?key|apikey|token|secret|password|passwd|uid)[\"']?\s*[:=]\s*[\"']?)"
_SECRET = re.compile(_SECRET_PREFIX + r"[A-Za-z0-9._~+/=-]{6,}")
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}\b")


def redact(text: str) -> str:
  text = _SECRET.sub(lambda match: match.group(1) + "[REDACTED]", text)
  return _LONG_TOKEN.sub("[REDACTED]", text)


def _read(path: Path, limit: int = 65536) -> str | None:
  try:
    with open(path, "rb") as stream:
      return stream.read(limit).decode("utf-8", "replace")
  except OSError:
    return None


def _params_dir() -> Path:
  return Path(os.environ.get("DIAG_PARAMS_DIR", "/data/params/d"))


def read_params(keys=PARAM_KEYS, directory: Path | None = None) -> dict:
  directory = directory or _params_dir()
  values = {}
  for key in keys:
    value = _read(directory / key, 4096)
    if value is not None:
      values[key] = redact(value.strip())
  return values


def top_processes(proc: Path = Path("/proc"), limit: int = TOP_PROCESSES) -> list[dict]:
  rows = []
  try:
    entries = [entry for entry in proc.iterdir() if entry.name.isdigit()]
  except OSError:
    return rows
  for entry in entries:
    status = _read(entry / "status", 8192)
    if not status:
      continue
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    try:
      rss_kb = int(fields.get("VmRSS", "0 kB").split()[0])
    except (ValueError, IndexError):
      continue
    cmdline = (_read(entry / "cmdline", 512) or "").replace("\0", " ").strip()
    rows.append({"pid": int(entry.name), "name": fields.get("Name", "").strip(), "rss_kb": rss_kb,
                 "cmd": redact(cmdline)[:200]})
  return sorted(rows, key=lambda row: row["rss_kb"], reverse=True)[:limit]


def tail_latest_log(directory: Path, limit: int = MAX_LOG_BYTES) -> str:
  try:
    files = [path for path in directory.iterdir() if path.is_file() and not path.is_symlink()]
  except OSError:
    return ""
  if not files:
    return ""
  latest = max(files, key=lambda path: path.stat().st_mtime)
  try:
    with open(latest, "rb") as stream:
      stream.seek(max(0, latest.stat().st_size - limit))
      return redact(stream.read(limit).decode("utf-8", "replace"))
  except OSError:
    return ""


def _git(*args, cwd="/data/openpilot") -> str | None:
  try:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5, check=True).stdout.strip()
  except (OSError, subprocess.SubprocessError):
    return None


def collect(proc: Path = Path("/proc"), log_dir: Path | None = None, params_dir: Path | None = None) -> dict:
  meminfo = _read(proc / "meminfo", 8192) or ""
  memory = {}
  for line in meminfo.splitlines():
    key, _, value = line.partition(":")
    if key in ("MemTotal", "MemAvailable", "MemFree", "Cached", "Shmem", "SwapTotal", "SwapFree"):
      memory[key] = value.strip()
  try:
    disk = os.statvfs("/data" if os.path.isdir("/data") else "/")
    disk_free = {"free_mb": disk.f_bavail * disk.f_frsize // 2**20, "total_mb": disk.f_blocks * disk.f_frsize // 2**20}
  except OSError:
    disk_free = {}
  return {
    "schema_version": 1,
    "created_at": time.time(),  # noqa: TID251 -- bundle metadata uses Unix time
    "uptime": (_read(proc / "uptime", 128) or "").strip(),
    "loadavg": (_read(proc / "loadavg", 128) or "").strip(),
    "memory": memory,
    "disk": disk_free,
    "top_processes": top_processes(proc),
    "params": read_params(directory=params_dir),
    "git": {"commit": _git("rev-parse", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(_git("status", "--porcelain"))},
    "log_tail_source": str(log_dir) if log_dir else None,
  }


def write_bundle(root: Path | None = None, proc: Path = Path("/proc"), log_dir: Path | None = None,
                 params_dir: Path | None = None, now: float | None = None) -> Path:
  root = ensure_dirs(root or diag_root())
  log_dir = log_dir or Path(os.environ.get("DIAG_LOG_DIR", "/data/log"))
  summary = collect(proc, log_dir, params_dir)
  stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(time.time() if now is None else now))  # noqa: TID251
  target = root / "bundles" / f"diag-{stamp}.tar.gz"
  members = {"summary.json": json.dumps(summary, indent=2, ensure_ascii=False).encode(),
             "swaglog_tail.txt": tail_latest_log(log_dir).encode()}
  # Kernel log (dmesg) needs root and can be large: read it over SSH when needed.
  temporary = target.with_suffix(".tmp")
  with tarfile.open(temporary, "w:gz") as archive:
    for name, data in members.items():
      info = tarfile.TarInfo(name)
      info.size, info.mtime, info.mode = len(data), int(summary["created_at"]), 0o600
      archive.addfile(info, io.BytesIO(data))
  os.chmod(temporary, 0o600)
  os.replace(temporary, target)
  bundles = sorted((root / "bundles").glob("diag-*.tar.gz"))
  for old in bundles[:-MAX_BUNDLES]:
    old.unlink(missing_ok=True)
  return target
