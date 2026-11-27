"""Drives the real sunnypilot.diag code for tools/remote_diag/e2e.sh (disposable container only)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

ROOT = Path("/cam")
for name, relative in [("openpilot", "."), ("openpilot.sunnypilot", "sunnypilot")]:
  module = ModuleType(name)
  module.__path__ = [str(ROOT / relative)]
  sys.modules[name] = module

import openpilot.sunnypilot.diag.transport as transport
from openpilot.sunnypilot.diag import devops, diagctl, diagd
from openpilot.sunnypilot.diag.config import diag_root

command = sys.argv[1]
if command == "diagctl":
  sys.exit(diagctl.main(sys.argv[2:]))
elif command == "diagd":
  transport.BACKOFF_S = (1., 1., 1.)  # first relay is dead on purpose: exercise the ladder quickly
  last = [None]

  def sleep(_seconds):
    status = json.loads((diag_root() / "status.json").read_text())
    shown = (status.get("state"), status.get("relay"), status.get("always_on"))
    if shown != last[0]:
      last[0] = shown
      print("  diagd status:", {k: status.get(k) for k in ("state", "relay", "always_on", "remaining_s")}, flush=True)
    time.sleep(0.5)
  diagd.run(iterations=44, sleep=sleep)
  print("  diagd final:", json.loads((diag_root() / "status.json").read_text())["state"])
elif command == "gitlab":
  def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)
  origin, repo = Path("/tmp/origin.git"), Path(os.environ["DIAG_OPENPILOT_DIR"])
  work = Path("/tmp/work")
  git("init", "--bare", "-b", "waze", str(origin), cwd="/tmp")
  git("clone", str(origin), str(work), cwd="/tmp")
  for args in (("config", "user.email", "e2e@example.invalid"), ("config", "user.name", "e2e")):
    git(*args, cwd=work)
  (work / "VERSION").write_text("v1\n")
  git("add", ".", cwd=work)
  git("commit", "-m", "v1", cwd=work)
  git("push", "origin", "HEAD:waze", cwd=work)
  git("clone", "-b", "waze", str(origin), str(repo), cwd="/tmp")
  (work / "VERSION").write_text("v2\n")
  git("commit", "-am", "v2", cwd=work)
  git("push", "origin", "HEAD:waze", cwd=work)

  params = Path(os.environ["DIAG_PARAMS_DIR"])
  (params / "IsOnroad").write_text("1")
  (params / "IsEngaged").write_text("1")
  assert diagctl.main(["update", "waze", "--parked"]) == 1, "must refuse while engaged"
  (params / "IsEngaged").write_text("0")
  assert diagctl.main(["update", "waze"]) == 1, "must refuse onroad without --parked"
  assert diagctl.main(["update", "waze", "--parked"]) == 0
  assert (repo / "VERSION").read_text() == "v2\n"
  print("  update: OK (v1 -> v2; refused while engaged / onroad without --parked)")
  assert diagctl.main(["rollback", "--parked"]) == 0
  assert (repo / "VERSION").read_text() == "v1\n"
  print("  rollback: OK (v2 -> v1)")
  snapshot = devops.live_snapshot()
  assert snapshot["drive"] == {"onroad": True, "engaged": False}
  print("  live snapshot: OK", snapshot["drive"])
