"""Time-limited activation and an append-only, bounded audit log.

The channel is off unless a session file names a future expiry. Nothing
renews a session automatically; expiry turns the channel off by itself.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from openpilot.sunnypilot.diag.config import ConfigError, atomic_write, config_stamp, diag_root, ensure_dirs, load_config

ALLOWED_DURATIONS_S = (3600, 4 * 3600, 24 * 3600)
MAX_DURATION_S = max(ALLOWED_DURATIONS_S)
AUDIT_MAX_LINES = 2000
AUDIT_KEEP_LINES = 1000


def _session_path(root: Path) -> Path:
  return root / "session.json"


def read_session(root: Path | None = None) -> dict | None:
  path = _session_path(root or diag_root())
  try:
    if path.is_symlink() or path.stat().st_size > 4096:
      return None
    session = json.loads(path.read_text(encoding="utf-8"))
  except (OSError, ValueError):
    return None
  until = session.get("enabled_until") if isinstance(session, dict) else None
  if type(until) not in (int, float):
    return None
  return session


def session_remaining_s(root: Path | None = None, now: float | None = None) -> float:
  session = read_session(root)
  if session is None:
    return 0.
  now = time.time() if now is None else now  # noqa: TID251 -- persisted expiry is Unix time
  remaining = session["enabled_until"] - now
  # A clock jump backwards (or a hand-edited file) must not yield a session
  # longer than the maximum: treat it as invalid, i.e. channel off.
  return remaining if 0 < remaining <= MAX_DURATION_S else 0.


def enable(duration_s: int, source: str, root: Path | None = None, now: float | None = None) -> float:
  if duration_s not in ALLOWED_DURATIONS_S:
    raise ValueError(f"duration must be one of {ALLOWED_DURATIONS_S} seconds")
  root = ensure_dirs(root)
  now = time.time() if now is None else now  # noqa: TID251 -- persisted expiry is Unix time
  until = now + duration_s
  atomic_write(_session_path(root), json.dumps({"enabled_until": until, "duration_s": duration_s, "source": source}).encode())
  audit("enable", root=root, now=now, duration_s=duration_s, source=source)
  return until


def disable(source: str, root: Path | None = None, now: float | None = None) -> None:
  root = root or diag_root()
  try:
    _session_path(root).unlink()
  except FileNotFoundError:
    pass
  audit("disable", root=root, now=now, source=source)


def audit(event: str, *, root: Path | None = None, now: float | None = None, **fields) -> None:
  root = root or diag_root()
  path = root / "audit.jsonl"
  record = {"t": round(time.time() if now is None else now, 3), "event": event,  # noqa: TID251 -- audit uses Unix time
            **{key: value for key, value in fields.items() if isinstance(value, (str, int, float, bool)) or value is None}}
  try:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
      stream.write(json.dumps(record, separators=(",", ":")) + "\n")
    if path.stat().st_size > AUDIT_MAX_LINES * 160:
      lines = path.read_text(encoding="utf-8").splitlines()
      if len(lines) > AUDIT_MAX_LINES:
        atomic_write(path, ("\n".join(lines[-AUDIT_KEEP_LINES:]) + "\n").encode())
  except OSError:
    pass  # Auditing must never break the channel or the caller.


class SessionGate:
  """Cheap manager predicate: active session, or a valid config with always_on.

  Files are re-read only when they change.
  """
  def __init__(self, root: Path | None = None, clock=time.time):  # noqa: TID251 -- expiry is persisted Unix time
    self._root, self._clock = root, clock
    self._stamp, self._until = None, None
    self._config_stamp, self._always_on = None, False

  def _always_on_enabled(self, root: Path) -> bool:
    stamp = config_stamp(root)
    if stamp != self._config_stamp:
      self._config_stamp = stamp
      try:
        config = load_config(root) if stamp is not None else None
        # Always-on remote access, or downloads routed through the bridge.
        self._always_on = config is not None and (config.always_on or (
          config.egress is not None and any(mode != "direct" for _, mode in config.egress.routes)))
      except ConfigError:
        self._always_on = False
    return self._always_on

  def __call__(self, started=None, params=None, CP=None) -> bool:
    root = self._root or diag_root()
    if self._always_on_enabled(root):
      return True
    try:
      stat = _session_path(root).stat()
      stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    except OSError:
      self._stamp, self._until = None, None
      return False
    if stamp != self._stamp:
      session = read_session(root)
      self._stamp, self._until = stamp, session["enabled_until"] if session else None
    if self._until is None:
      return False
    remaining = self._until - self._clock()
    return 0 < remaining <= MAX_DURATION_S
