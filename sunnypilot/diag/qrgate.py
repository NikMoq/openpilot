"""QR import paths and the manager predicate. Stdlib only: imported by process_config at manager start."""
from __future__ import annotations

import time
from pathlib import Path

from openpilot.sunnypilot.diag.config import diag_root, private_dir

REQUEST_TTL_S = 60.0  # the UI refreshes the request every 15 s while its screen is open


def qr_dir(root: Path) -> Path:
  return root / "qr"


def request_path(root: Path) -> Path:
  return qr_dir(root) / "request.json"


def state_path(root: Path) -> Path:
  return qr_dir(root) / "state.json"


def confirm_path(root: Path) -> Path:
  return qr_dir(root) / "confirm.json"


def pending_path(root: Path) -> Path:
  return private_dir(root) / "qr_pending.bin"


def request_fresh(root: Path, now: float) -> bool:
  try:
    mtime = request_path(root).stat().st_mtime
  except OSError:
    return False
  return abs(now - mtime) < REQUEST_TTL_S


class QrScanGate:
  """Manager predicate: offroad and the QR screen is open (fresh request file)."""

  def __init__(self, root: Path | None = None, clock=time.time):  # noqa: TID251 -- compared with file mtime
    self._root, self._clock = root, clock

  def __call__(self, started=False, params=None, CP=None) -> bool:
    return not started and request_fresh(self._root or diag_root(), self._clock())
