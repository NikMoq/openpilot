"""Bound heap growth in the long-running mapd camera process.

mapd_manager calls config_realtime_process(), which runs gc.disable(). Reference
cycles are then never reclaimed: every urllib opener (handlers <-> opener), every
stored exception (exception -> traceback -> frames -> locals, which can include
multi-megabyte provider responses after a network failure) and similar graphs
stay resident forever. On top of that, provider fetch threads parse large JSON
payloads; with glibc's default of up to 8*cores malloc arenas each thread can
land in a fresh arena, so freed memory is not returned to the OS. Together this
ratchets resident memory up until selfdrived reports lowMemory (>90%) and
refuses to engage until reboot.

This module only performs memory housekeeping from mapd's 1 Hz loop. It never
touches camera data, selection policy or timing, so camera behaviour is
unchanged. The cyclic collector stays disabled between explicit collections, so
the realtime loop keeps its predictable timing.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import gc
import platform
import time

M_ARENA_MAX = -8  # glibc <malloc.h>
DEFAULT_ARENA_MAX = 2
TRIM_INTERVAL_S = 30.
REPORT_INTERVAL_S = 60.


def _load_libc():
  if platform.system() != "Linux":
    return None
  try:
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    # musl and other non-glibc libcs do not provide these symbols.
    libc.mallopt.argtypes = (ctypes.c_int, ctypes.c_int)
    libc.mallopt.restype = ctypes.c_int
    libc.malloc_trim.argtypes = (ctypes.c_size_t,)
    libc.malloc_trim.restype = ctypes.c_int
    return libc
  except (OSError, AttributeError):
    return None


def read_rss_kb(path="/proc/self/status"):
  try:
    with open(path, encoding="ascii", errors="ignore") as status:
      for line in status:
        if line.startswith("VmRSS:"):
          return int(line.split()[1])
  except (OSError, ValueError, IndexError):
    pass
  return None


class MemoryGuard:
  def __init__(self, *, libc=None, monotonic=time.monotonic, logger=None, arena_max=DEFAULT_ARENA_MAX,
               rss_reader=read_rss_kb, collect=gc.collect):
    self._libc = libc if libc is not None else _load_libc()
    self._monotonic = monotonic
    self._logger = logger
    self._rss_reader = rss_reader
    self._collect = collect
    self._next_trim = -float("inf")
    self._next_report = -float("inf")
    self.peak_rss_kb = 0
    self.last_collected = 0
    self.arena_limited = False
    if self._libc is not None and arena_max:
      try:
        # Must run before provider threads start; existing arenas stay valid.
        self.arena_limited = bool(self._libc.mallopt(M_ARENA_MAX, int(arena_max)))
      except Exception:
        self.arena_limited = False

  def trim(self):
    if self._libc is None:
      return False
    try:
      return bool(self._libc.malloc_trim(0))
    except Exception:
      return False

  def tick(self):
    now = self._monotonic()
    if now >= self._next_trim:
      self._next_trim = now + TRIM_INTERVAL_S
      try:
        # Free unreachable cycles first so the trim can release their pages.
        self.last_collected = int(self._collect() or 0)
      except Exception:
        self.last_collected = 0
      self.trim()
    if now >= self._next_report:
      self._next_report = now + REPORT_INTERVAL_S
      rss = self._rss_reader()
      if rss is not None:
        self.peak_rss_kb = max(self.peak_rss_kb, rss)
        if self._logger is not None:
          try:
            self._logger("mapd_memory", rss_kb=rss, peak_rss_kb=self.peak_rss_kb, arena_limited=self.arena_limited,
                         gc_collected=self.last_collected)
          except Exception:
            pass
