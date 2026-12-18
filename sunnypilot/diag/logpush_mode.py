"""What the comma sends to the owner's server: the "Logs to server" switch (Developer panel).

LogPushMode: 0 = nothing, 1 = drive logs (rlog/qlog + ICBM status), 2 = logs and road/wide camera video
(also turns the video encoder on while driving). A missing or broken value means 1, the behaviour before
the switch existed. The key is not compiled into the shipped params_pyx.so, so it is read and written as
a plain file (the manager keeps it across clear_all, see system/manager/ui_params.py).
Remotely: `echo 2 > /data/params/d/LogPushMode` (the UI shows it next time the panel opens).
"""
from __future__ import annotations

import os

KEY = "LogPushMode"
OFF, LOGS, VIDEO = 0, 1, 2
DEFAULT = LOGS


def _path(params) -> str:
  return params.get_param_path(KEY)


def read_mode(params) -> int:
  try:
    with open(_path(params), "rb") as f:
      value = int(f.read().strip() or b"x")
  except (OSError, ValueError):
    return DEFAULT
  return value if value in (OFF, LOGS, VIDEO) else DEFAULT


def ensure_default(params) -> None:
  """Write the default once so the UI (which shows a missing value as the first button, "Off") matches."""
  path = _path(params)
  if os.path.exists(path):
    return
  tmp = path + ".tmp_logpush"
  with open(tmp, "w") as f:
    f.write(str(DEFAULT))
    f.flush()
    os.fsync(f.fileno())
  os.replace(tmp, path)


def video_enabled(params) -> bool:
  return read_mode(params) == VIDEO
