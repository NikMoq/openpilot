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
elif command == "transports":
  from dataclasses import replace
  from openpilot.sunnypilot.diag.config import load_config
  transport.BACKOFF_S = (1.,)
  config = load_config()
  failures = []
  for relay in config.servers:
    if relay.transport is None:
      continue
    single = replace(config, servers=(relay,))
    supervisor = transport.TunnelSupervisor(single, diag_root())
    deadline, state = time.monotonic() + 30, None
    while time.monotonic() < deadline:
      state = supervisor.step(True)["state"]
      if state == "connected":
        break
      time.sleep(0.5)
    login = subprocess.run(["ssh", "-i", "/root/home_key", "-p", "22001", "-o", "StrictHostKeyChecking=no",
                            "-o", "UserKnownHostsFile=/dev/null", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR",
                            "-o", "ConnectTimeout=10", "comma@127.0.0.1", "echo DEVICE_OK"],
                           capture_output=True, text=True, timeout=30)
    ok = state == "connected" and "DEVICE_OK" in login.stdout
    print(f"  {relay.name:<22} {relay.transport['protocol']:<14} {'OK' if ok else 'FAIL'} ({state})", flush=True)
    if not ok:
      failures.append(relay.name)
    supervisor.stop()
    time.sleep(1)
  if failures:
    sys.exit("transports failed: " + ", ".join(failures))
elif command == "egress":
  from dataclasses import replace
  from openpilot.sunnypilot.diag import egress, git_proxy
  from openpilot.sunnypilot.diag.config import EgressConfig, load_config
  config = load_config()
  for protocol in ("vless-reality", "hysteria2"):
    relay = next(s for s in config.servers if s.transport and s.transport["protocol"] == protocol)
    routes = (("osm", "bridge"), ("updates", "auto"))
    manager = egress.EgressManager(replace(config, egress=EgressConfig(relay.name, routes, 1088)), diag_root())
    status = manager.step()
    assert status["bridge"] == "up", status
    proxy = subprocess.run(["git", "config", git_proxy.GIT_KEY], cwd=os.environ["DIAG_OPENPILOT_DIR"],
                           env=git_proxy.git_env(), capture_output=True, text=True).stdout.strip()
    osm_env = egress.osm_env_path().read_text()
    public = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "20",
                             "--socks5-hostname", "127.0.0.1:1088", "https://github.com"], capture_output=True, text=True).stdout
    private = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "8",
                              "--socks5-hostname", "127.0.0.1:1088", "http://172.17.0.1:80"], capture_output=True, text=True).stdout
    other_port = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "8",
                                 "--socks5-hostname", "127.0.0.1:1088", "http://portquiz.net:8080"], capture_output=True, text=True).stdout
    blocked = f"private 172.17.0.1 -> {private or 'refused'}; port 8080 -> {other_port or 'refused'}"
    print(f"  {protocol}: bridge up; github.com via bridge -> HTTP {public}; {blocked}")
    print(f"    git {git_proxy.GIT_KEY}={proxy}; osm.env: {osm_env.splitlines()[0] if osm_env else '(empty)'}")
    assert public in ("200", "301", "302"), public
    assert private in ("", "000"), private
    assert other_port in ("", "000"), other_port
    assert proxy == "socks5h://127.0.0.1:1088" and "HTTPS_PROXY=socks5://127.0.0.1:1088" in osm_env
    manager.stop()
    assert egress.osm_env_path().read_text() == ""
    assert subprocess.run(["git", "config", git_proxy.GIT_KEY], cwd=os.environ["DIAG_OPENPILOT_DIR"],
                          env=git_proxy.git_env()).returncode == 1
  print("  egress: OK (routes applied while up, reverted to direct on stop; private nets and other ports refused)")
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
