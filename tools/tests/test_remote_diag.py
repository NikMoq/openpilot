"""Remote diagnostics foundation: config, session, audit, bundle, tunnel ladder, daemon, CLI."""
import json
import os
import sys
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
for name, relative in [('openpilot', '.'), ('openpilot.sunnypilot', 'sunnypilot')]:
  if name not in sys.modules:
    module = ModuleType(name)
    module.__path__ = [str(ROOT / relative)]
    sys.modules[name] = module

from openpilot.sunnypilot.diag import bundle, diagctl, diagd, session, transport
from openpilot.sunnypilot.diag.config import EXAMPLE_CONFIG, ConfigError, load_config, parse_config

HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
NOW = 1_800_000_000.0


def config_payload(**server_changes):
  server = dict(name="ru", host="diag.example.ru", port=443, user="tunnel", remote_port=22001, host_key=HOST_KEY)
  server.update(server_changes)
  return {"schema_version": 1, "device_name": "mrone", "servers": [server, dict(server, name="eu", host="203.0.113.7",
                                                                               proxy_command="nc -X 5 -x 127.0.0.1:1080 %h %p")]}


@pytest.fixture
def root(tmp_path):
  path = tmp_path / "diag"
  (path / "private").mkdir(parents=True)
  (path / "config.json").write_text(json.dumps(config_payload()))
  return path


def test_valid_config_and_rejections():
  config = parse_config(config_payload())
  assert [s.name for s in config.servers] == ["ru", "eu"] and config.servers[1].proxy_command
  for change in ({"host": "bad host"}, {"user": "Root!"}, {"remote_port": 0}, {"host_key": "ssh-ed25519 short"},
                 {"proxy_command": "nc\nrm -rf /"}):
    with pytest.raises(ConfigError):
      parse_config(config_payload(**change))
  with pytest.raises(ConfigError):
    parse_config(EXAMPLE_CONFIG)  # Placeholders must be replaced before use.
  duplicate = config_payload()
  duplicate["servers"][1]["name"] = "ru"
  with pytest.raises(ConfigError):
    parse_config(duplicate)


def test_session_is_time_limited_and_rejects_clock_tricks(root):
  assert session.session_remaining_s(root, now=NOW) == 0
  with pytest.raises(ValueError):
    session.enable(999, "test", root=root, now=NOW)
  session.enable(4 * 3600, "test", root=root, now=NOW)
  assert session.session_remaining_s(root, now=NOW + 60) == pytest.approx(4 * 3600 - 60)
  assert session.session_remaining_s(root, now=NOW + 4 * 3600) == 0
  # Clock jumped backwards by a day: the session would exceed 24 h -> treated as off.
  assert session.session_remaining_s(root, now=NOW - 86400) == 0
  session.disable("test", root=root, now=NOW)
  assert session.session_remaining_s(root, now=NOW) == 0
  events = [json.loads(line)["event"] for line in (root / "audit.jsonl").read_text().splitlines()]
  assert events == ["enable", "disable"]


def test_session_gate_follows_file_changes(root):
  clock = [NOW]
  gate = session.SessionGate(root, clock=lambda: clock[0])
  assert not gate()
  session.enable(3600, "test", root=root, now=NOW)
  assert gate(True, None, None)
  clock[0] += 3601
  assert not gate()
  session.disable("test", root=root)
  assert not gate()


def test_audit_log_stays_bounded(root, monkeypatch):
  monkeypatch.setattr(session, "AUDIT_MAX_LINES", 20)
  monkeypatch.setattr(session, "AUDIT_KEEP_LINES", 10)
  for index in range(400):
    session.audit("tick", root=root, n=index, note="x" * 200)
  lines = (root / "audit.jsonl").read_text().splitlines()
  assert 10 <= len(lines) <= 20 and json.loads(lines[-1])["n"] == 399


def fake_system(tmp_path):
  proc = tmp_path / "proc"
  for pid, name, rss, cmd in ((101, "python3", 512000, "python -m sunnypilot.mapd.mapd_manager"),
                              (202, "ui", 90000, "./ui"), (303, "kworker", 0, "")):
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    (entry / "status").write_text(f"Name:\t{name}\nVmRSS:\t{rss} kB\n")
    (entry / "cmdline").write_bytes(cmd.replace(" ", "\0").encode())
  (proc / "meminfo").write_text("MemTotal: 3800000 kB\nMemAvailable: 300000 kB\nShmem: 1000 kB\n")
  (proc / "uptime").write_text("1234.5 100.0\n")
  (proc / "loadavg").write_text("1.0 0.5 0.2 1/100 999\n")
  params = tmp_path / "params"
  params.mkdir()
  (params / "SpeedCameraWazeStatus").write_text("ready: 94 warnings; 26 verified limits")
  (params / "SpeedCameraYandexError").write_text("token=abcdef1234567890SECRET")
  (params / "YandexApiKey").write_text("must-never-be-read")
  logs = tmp_path / "log"
  logs.mkdir()
  (logs / "swaglog.0001").write_text("old\n")
  (logs / "swaglog.0002").write_text("mapd_memory rss_kb=512000\nAuthorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig\n")
  os.utime(logs / "swaglog.0001", (NOW - 100, NOW - 100))
  os.utime(logs / "swaglog.0002", (NOW, NOW))
  return proc, params, logs


def test_bundle_is_redacted_bounded_and_allowlisted(tmp_path, root):
  proc, params, logs = fake_system(tmp_path)
  paths = [bundle.write_bundle(root, proc=proc, log_dir=logs, params_dir=params, now=NOW + i) for i in range(7)]
  kept = sorted((root / "bundles").glob("diag-*.tar.gz"))
  assert len(kept) == bundle.MAX_BUNDLES and paths[-1] in kept
  with tarfile.open(paths[-1]) as archive:
    summary = json.loads(archive.extractfile("summary.json").read())
    log_tail = archive.extractfile("swaglog_tail.txt").read().decode()
  assert [p["pid"] for p in summary["top_processes"]][:2] == [101, 202]
  assert summary["params"]["SpeedCameraWazeStatus"].startswith("ready")
  assert "SECRET" not in json.dumps(summary) and "YandexApiKey" not in summary["params"]
  assert summary["memory"]["MemAvailable"] == "300000 kB"
  assert "mapd_memory" in log_tail and "eyJhbGci" not in log_tail


def test_ssh_command_pins_host_key_and_exposes_loopback_only(root):
  config = load_config(root)
  direct, proxied = config.servers
  command = transport.ssh_command(direct, config, root)
  assert command[-1] == "tunnel@diag.example.ru" and "-N" in command
  assert "StrictHostKeyChecking=yes" in command and "BatchMode=yes" in command and "ExitOnForwardFailure=yes" in command
  assert command[command.index("-R") + 1] == "127.0.0.1:22001:127.0.0.1:22"
  assert not any(part.startswith("ProxyCommand=") for part in command)
  assert "ProxyCommand=nc -X 5 -x 127.0.0.1:1080 %h %p" in transport.ssh_command(proxied, config, root)
  known = transport.write_known_hosts(direct, root).read_text()
  assert known == f"diag-relay-ru {HOST_KEY}\n"


class FakeProc:
  def __init__(self):
    self.code, self.signals = None, []

  def poll(self):
    return self.code

  def send_signal(self, sig):
    self.signals.append(sig)
    self.code = -sig

  def wait(self, timeout=None):
    return self.code

  def kill(self):
    self.code = -9


def test_supervisor_ladder_backoff_and_shutdown(root):
  clock, spawned = [100.], []

  def spawn(command):
    spawned.append(command[-1])
    proc = FakeProc()
    spawned_procs.append(proc)
    return proc
  spawned_procs = []
  supervisor = transport.TunnelSupervisor(load_config(root), root, spawn=spawn, clock=lambda: clock[0])
  assert supervisor.step(True)["state"] == "no_device_key"
  transport.device_key(root).write_text("synthetic private key")
  assert supervisor.step(True)["state"] == "connecting"
  clock[0] += transport.CONNECTED_AFTER_S
  assert supervisor.step(True) == {"state": "connected", "relay": "ru", "failures": 0}
  spawned_procs[-1].code = 255  # relay dropped
  status = supervisor.step(True)
  assert status["state"] == "waiting" and supervisor.server.name == "eu"
  clock[0] += transport.BACKOFF_S[0] - 1
  supervisor.step(True)
  assert spawned == ["tunnel@diag.example.ru"]
  clock[0] += 1
  supervisor.step(True)
  assert spawned == ["tunnel@diag.example.ru", "tunnel@203.0.113.7"]
  live = spawned_procs[-1]
  assert supervisor.step(False)["state"] == "idle" and live.signals and supervisor.proc is None
  events = [json.loads(line)["event"] for line in (root / "audit.jsonl").read_text().splitlines()]
  assert events[:4] == ["connecting", "connected", "tunnel_exit", "connecting"] and events[-1] == "disconnected"


def fake_keygen(root, comment="x"):
  key = transport.device_key(root)
  key.parent.mkdir(parents=True, exist_ok=True)
  key.write_text("synthetic private key")
  key.with_suffix(".pub").write_text(f"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDevicePublicKeyForTestsOnly000000 {comment}\n")
  return key


class FakeSupervisor:
  instances = []

  def __init__(self, config, root):
    self.config, self.active, self.stopped = config, [], False
    FakeSupervisor.instances.append(self)

  def step(self, active):
    self.active.append(active)
    return {"state": "connected" if active else "idle"}

  def stop(self):
    self.stopped = True


def test_diagd_reports_config_errors_and_closes_tunnel(tmp_path, root, monkeypatch):
  broken = tmp_path / "broken"
  broken.mkdir()
  diagd.run(broken, iterations=2, sleep=lambda _s: None, keygen=fake_keygen)
  assert json.loads((broken / "status.json").read_text())["state"] == "stopped"

  FakeSupervisor.instances = []
  session.enable(3600, "test", root=root)
  writes = []
  original = diagd.write_status
  monkeypatch.setattr(diagd, "write_status", lambda r, s: (writes.append(s["state"]), original(r, s)))
  diagd.run(root, iterations=3, sleep=lambda _s: None, supervisor_factory=FakeSupervisor, keygen=fake_keygen)
  supervisor, = FakeSupervisor.instances
  assert supervisor.active == [True, True, True] and supervisor.stopped
  assert writes == ["connected", "stopped"]  # Unchanged status is not rewritten every loop.
  assert transport.device_key(root).is_file()  # Generated on first use.


def test_always_on_runs_without_session_and_config_edits_reconnect(root):
  FakeSupervisor.instances = []
  gate = session.SessionGate(root)
  assert not gate()
  payload = config_payload()
  payload["always_on"] = True
  (root / "config.json").write_text(json.dumps(payload))
  assert gate()  # Manager starts diagd although no session exists.
  edits = iter([None, "edit"])

  def sleep(_seconds):
    if next(edits, None) == "edit":
      payload["servers"] = payload["servers"][:1]
      (root / "config.json").write_text(json.dumps(payload) + " ")
  diagd.run(root, iterations=3, sleep=sleep, supervisor_factory=FakeSupervisor, keygen=fake_keygen)
  first, second = FakeSupervisor.instances
  assert first.stopped and first.active[0] is True and len(second.config.servers) == 1
  assert json.loads((root / "status.json").read_text())["state"] == "stopped"
  payload["always_on"] = "yes"
  (root / "config.json").write_text(json.dumps(payload))
  assert not gate()  # Invalid config never keeps the channel open.


def test_setup_writes_valid_config_adds_relays_and_home_key(tmp_path, monkeypatch, capsys):
  monkeypatch.setattr(diagctl, "generate_device_key", fake_keygen)
  params = tmp_path / "params"
  params.mkdir()
  (params / "GithubSshKeys").write_text("ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQExistingGithubKeyMaterial0000 github\n")
  monkeypatch.setenv("DIAG_PARAMS_DIR", str(params))
  root = tmp_path / "setup"
  home = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHomeKeyMaterialForTestsOnly0000000000 home-comma-diag"
  assert diagctl.main(["setup", "--host", "diag.example.ru", "--host-key", f"diag.example.ru {HOST_KEY}",
                       "--home-key", home], root=root) == 0
  out = capsys.readouterr().out
  assert 'setup_relay.sh add-device "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDevicePublicKeyForTestsOnly000000' in out
  config = load_config(root)
  assert config.servers[0].host_key == HOST_KEY and config.servers[0].port == 443 and not config.always_on
  assert diagctl.main(["setup", "--add", "--name", "eu", "--host", "203.0.113.7", "--port", "22", "--host-key", HOST_KEY,
                       "--always-on", "--home-key", home], root=root) == 0
  config = load_config(root)
  assert [s.name for s in config.servers] == ["relay1", "eu"] and config.always_on
  keys = (params / "GithubSshKeys").read_text().splitlines()
  assert keys[0].startswith("ssh-rsa") and keys.count(home) == 1  # Existing key kept, home key added once.
  assert diagctl.main(["setup", "--host", "bad host", "--host-key", HOST_KEY], root=root) == 1


def test_host_key_normalization():
  assert diagctl.normalize_host_key(f"diag.example.ru {HOST_KEY}") == HOST_KEY
  assert diagctl.normalize_host_key(f"  {HOST_KEY}\n") == HOST_KEY


class FakeGit:
  def __init__(self, dirty=""):
    self.calls, self.dirty, self.head = [], dirty, "a" * 40

  def __call__(self, args, cwd, timeout=120):
    self.calls.append(args[0])
    if args[0] == "status":
      return self.dirty
    if args[:2] == ["rev-parse", "HEAD"]:
      return self.head
    if args[0] == "rev-parse":
      return "waze"
    if args[0] == "checkout":
      self.head = "b" * 40 if args[-1].startswith("refs/") else args[-1]
    return ""


def test_update_guards_and_rollback(tmp_path):
  from openpilot.sunnypilot.diag import devops
  params, root = tmp_path / "params", tmp_path / "diag"
  params.mkdir()
  (params / "IsEngaged").write_text("1")
  with pytest.raises(devops.GuardError, match="активен"):
    devops.update("waze", parked=True, root=root, params_dir=params, git=FakeGit())
  (params / "IsEngaged").write_text("0")
  (params / "IsOnroad").write_text("1")
  with pytest.raises(devops.GuardError, match="--parked"):
    devops.update("waze", root=root, params_dir=params, git=FakeGit())
  with pytest.raises(devops.GuardError, match="ветки"):
    devops.update("../etc", parked=True, root=root, params_dir=params, git=FakeGit())
  with pytest.raises(devops.GuardError, match="незакоммиченные"):
    devops.update("waze", parked=True, root=root, params_dir=params, git=FakeGit(dirty=" M file"))
  git, reboots = FakeGit(), []
  result = devops.update("waze", parked=True, reboot=True, root=root, params_dir=params, git=git,
                         rebooter=lambda: reboots.append(1))
  assert result["commit"] == "b" * 40 and result["previous"]["commit"] == "a" * 40 and reboots == [1]
  assert git.calls.index("fetch") < git.calls.index("checkout")
  back = devops.rollback(parked=True, root=root, params_dir=params, git=git)
  assert back == {"branch": "waze", "commit": "a" * 40} and git.head == "a" * 40


def test_diagctl_init_enable_status_and_server_line(tmp_path, capsys):
  root = tmp_path / "fresh"
  assert diagctl.main(["init"], root=root) == 0
  assert diagctl.main(["init"], root=root) == 1
  assert diagctl.main(["enable", "4h"], root=root) == 1  # Example placeholders refuse activation.
  (root / "config.json").write_text(json.dumps(config_payload()))
  assert diagctl.main(["enable", "4h"], root=root) == 0
  assert session.session_remaining_s(root) > 0
  assert diagctl.main(["status"], root=root) == 0
  assert '"session_remaining_s"' in capsys.readouterr().out
  assert diagctl.main(["disable"], root=root) == 0 and session.session_remaining_s(root) == 0
  line = diagctl.server_authorized_line("ssh-ed25519 AAAAkey comma", 22001)
  assert line == 'restrict,port-forwarding,permitlisten="127.0.0.1:22001",command="/bin/false" ssh-ed25519 AAAAkey comma'


def test_manager_starts_diagd_only_through_session_gate():
  source = (ROOT / "system/manager/process_config.py").read_text(encoding="utf-8")
  assert 'PythonProcess("diagd", "sunnypilot.diag.diagd", diag_session_active)' in source
  assert "diag_session_active = SessionGate()" in source
