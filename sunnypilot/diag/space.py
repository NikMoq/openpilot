"""What the deleter frees first when the comma runs out of space: logs matter more than video.

18.12.2026: video (~160 MB/min) filled the disk, the stock deleter removed the oldest whole segments and
35 minutes of drive logs that had not reached the server yet were lost. Order now:
  1. segments already fully on the server (logs, and video if any) - nothing is lost;
  2. video files of segments not sent yet - their logs stay;
  3. only then the stock order (oldest whole segment first), done by the stock deleter itself.
Only closed segments are touched (never what loggerd/encoderd still writes). "Sent" comes from logpushd's
uploaded.txt / skipped.txt; without a configured log push nothing counts as sent, so only step 2 applies.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from openpilot.sunnypilot.diag import logpushd


def pick(realdata: Path, done: set[str]) -> tuple[str, list[Path]] | None:
  """("sent", [segment dir]) or ("video", [video files]) to delete next, or None (leave it to the stock order)."""
  segs = logpushd.closed_segments(realdata)
  for seg in segs:
    data = [n for n in logpushd.FILES + logpushd.VIDEO_FILES if (seg / n).is_file()]
    if data and all(f"{seg.name}/{n}" in done for n in data):
      return "sent", [seg]
  for seg in segs:
    video = [seg / n for n in logpushd.VIDEO_FILES if (seg / n).is_file()]
    if video:
      return "video", video
  return None


def free_space_step(realdata: Path, log=None) -> bool:
  """Delete one thing by the order above; False = nothing of ours to delete, use the stock order."""
  choice = pick(realdata, logpushd.load_done())
  if choice is None:
    return False
  kind, paths = choice
  for p in paths:
    if log is not None:
      log(f"deleter ({kind}): {p}")
    if p.is_dir():
      shutil.rmtree(p)
    else:
      p.unlink(missing_ok=True)
  return True
