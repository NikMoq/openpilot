"""Run provider network/parse workers at normal priority.

mapd_manager is SCHED_FIFO (config_realtime_process). Threads inherit that
policy, and so do child processes they spawn, so multi-megabyte JSON parsing in
Waze/Yandex workers would otherwise preempt every normal-priority process on
cores 0-3. The offline OSM bridge worker already lowers itself the same way.
"""
import os
import threading


def lower_current_thread_priority() -> bool:
  try:
    tid = threading.get_native_id()
    if hasattr(os, 'sched_setscheduler'):
      os.sched_setscheduler(tid, os.SCHED_OTHER, os.sched_param(0))
    if hasattr(os, 'setpriority'):
      os.setpriority(os.PRIO_PROCESS, tid, 10)
    return True
  except (OSError, AttributeError, ValueError):
    return False  # Best effort: acquisition still works at the inherited priority.
