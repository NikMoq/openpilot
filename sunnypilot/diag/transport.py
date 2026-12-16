"""Reverse SSH tunnel ladder to owner relays.

The device dials out (works behind phone-hotspot/CGNAT NAT) and exposes its
local sshd on the relay's loopback only. End-to-end authentication stays
SSH: the relay host key is pinned, the device key is private to the device and
the owner logs in with their own key. Relays are tried in configured order; a
relay's proxy_command can carry the same SSH over an obfuscating local client.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from openpilot.sunnypilot.diag import subscription
from openpilot.sunnypilot.diag.config import DiagConfig, RelayServer, atomic_write, private_dir
from openpilot.sunnypilot.diag.protocols import SUBSCRIPTION, client_config, helper_command
from openpilot.sunnypilot.diag.session import audit

CONNECTED_AFTER_S = 10.  # ExitOnForwardFailure: alive this long == forwarding established
STABLE_AFTER_S = 120.    # resets the failure backoff
BACKOFF_S = (5., 10., 30., 60., 120.)
HELPER_READY_S = 15.
TUNNEL_SOCKS_BASE = 10800
HELPER_NICE = 19
SOCKS_CONNECT = Path(__file__).with_name("socks_connect.py")


def _default_spawn(command):
  return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          start_new_session=True)


def _terminate(proc) -> None:
  if proc is None or proc.poll() is not None:
    return
  try:
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5)
  except subprocess.TimeoutExpired:
    proc.kill()
    try:
      proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
      pass
  except OSError:
    pass


def _lower_priority(proc) -> None:
  """Helpers yield the CPU to everything else on the device (driving processes run realtime anyway)."""
  pid = getattr(proc, "pid", None)
  if isinstance(pid, int) and hasattr(os, "setpriority"):
    try:
      os.setpriority(os.PRIO_PROCESS, pid, HELPER_NICE)
    except OSError:
      pass


def port_open(port: int, host: str = "127.0.0.1") -> bool:
  try:
    with socket.create_connection((host, port), timeout=0.5):
      return True
  except OSError:
    return False


class Helper:
  """Local Xray/Hysteria2 client exposing SOCKS5 on 127.0.0.1:socks_port."""
  def __init__(self, transport: dict, socks_port: int, config_path: Path, *, spawn=None, ready=port_open,
               clock=time.monotonic, sleep=time.sleep):
    self.transport, self.socks_port, self.config_path = transport, socks_port, config_path
    self._spawn, self._ready, self._clock, self._sleep = spawn or _default_spawn, ready, clock, sleep
    self.proc = None

  def start(self) -> None:
    if self.transport["protocol"] == SUBSCRIPTION:
      config = subscription.helper_config(self.config_path.parent, self.socks_port)  # OSError until servers are known
    else:
      config = client_config(self.transport, self.socks_port)
    atomic_write(self.config_path, json.dumps(config).encode())
    self.proc = self._spawn(helper_command(self.transport, self.config_path))
    _lower_priority(self.proc)
    deadline = self._clock() + HELPER_READY_S
    while self._clock() < deadline:
      if self.proc.poll() is not None:
        raise OSError(f"{self.transport['protocol']} helper exited ({self.proc.poll()})")
      if self._ready(self.socks_port):
        return
      self._sleep(0.2)
    self.stop()
    raise OSError(f"{self.transport['protocol']} helper not ready")

  def alive(self) -> bool:
    return self.proc is not None and self.proc.poll() is None

  def stop(self) -> None:
    proc, self.proc = self.proc, None
    _terminate(proc)


def device_key(root: Path | None = None) -> Path:
  return private_dir(root) / "id_ed25519"


def known_hosts_path(server: RelayServer, root: Path | None = None) -> Path:
  return private_dir(root) / f"known_hosts_{server.name}"


def host_alias(server: RelayServer) -> str:
  return f"diag-relay-{server.name}"


def write_known_hosts(server: RelayServer, root: Path | None = None) -> Path:
  path = known_hosts_path(server, root)
  atomic_write(path, f"{host_alias(server)} {server.host_key}\n".encode())
  return path


def ssh_command(server: RelayServer, config: DiagConfig, root: Path | None = None, socks_port: int | None = None) -> list[str]:
  command = [
    "ssh", "-N", "-T",
    "-o", "BatchMode=yes",
    "-o", "ExitOnForwardFailure=yes",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=3",
    "-o", "ConnectTimeout=20",
    "-o", "StrictHostKeyChecking=yes",
    "-o", f"UserKnownHostsFile={known_hosts_path(server, root)}",
    "-o", "GlobalKnownHostsFile=/dev/null",
    "-o", f"HostKeyAlias={host_alias(server)}",
    "-o", "IdentitiesOnly=yes",
    "-o", "PasswordAuthentication=no",
    "-o", "ControlMaster=no",
    "-i", str(device_key(root)),
    "-p", str(server.port),
    "-R", f"127.0.0.1:{server.remote_port}:127.0.0.1:{config.local_port}",
  ]
  if socks_port is not None:
    command += ["-o", f"ProxyCommand={sys.executable} {SOCKS_CONNECT} 127.0.0.1 {socks_port} %h %p"]
  elif server.proxy_command:
    command += ["-o", f"ProxyCommand={server.proxy_command}"]
  return command + [f"{server.user}@{server.host}"]


class TunnelSupervisor:
  def __init__(self, config: DiagConfig, root: Path | None = None, *, spawn=None, clock=time.monotonic, helper_factory=None):
    self.config, self.root = config, root
    self._spawn = spawn or _default_spawn
    self._clock = clock
    self._helper_factory = helper_factory or (lambda transport, port, path: Helper(transport, port, path))
    self.helper = None
    self.index = 0
    self.failures = 0
    self.proc = None
    self.started_at = None
    self.next_attempt = -float("inf")
    self.connected_logged = False

  @property
  def server(self) -> RelayServer:
    return self.config.servers[self.index]

  def subscription_socks_port(self) -> int | None:
    """SOCKS port of a running VPN-subscription helper (lets a refresh go through the VPN itself)."""
    transport = self.server.transport
    if self.helper is not None and self.helper.alive() and transport and transport["protocol"] == SUBSCRIPTION:
      return TUNNEL_SOCKS_BASE + self.index
    return None

  def status(self) -> dict:
    if self.proc is None:
      state = "waiting" if self.next_attempt > self._clock() else "idle"
    else:
      state = "connected" if self._clock() - self.started_at >= CONNECTED_AFTER_S else "connecting"
    return {"state": state, "relay": self.server.name if self.proc is not None or self.failures else None,
            "failures": self.failures}

  def _start(self) -> None:
    server = self.server
    write_known_hosts(server, self.root)
    socks_port = None
    if server.transport is not None:
      socks_port = TUNNEL_SOCKS_BASE + self.index
      self.helper = self._helper_factory(server.transport, socks_port, private_dir(self.root) / f"helper_{server.name}.json")
      self.helper.start()
    try:
      self.proc = self._spawn(ssh_command(server, self.config, self.root, socks_port))
    except OSError:
      self._stop_helper()
      raise
    self.started_at = self._clock()
    self.connected_logged = False
    audit("connecting", root=self.root, relay=server.name,
          transport=server.transport["protocol"] if server.transport else "ssh")

  def _stop_helper(self) -> None:
    helper, self.helper = self.helper, None
    if helper is not None:
      helper.stop()

  def stop(self) -> None:
    proc, self.proc = self.proc, None
    if proc is None:
      self._stop_helper()
      return
    _terminate(proc)
    self._stop_helper()
    audit("disconnected", root=self.root, relay=self.server.name)

  def step(self, active: bool) -> dict:
    now = self._clock()
    if not active:
      self.stop()
      self.failures, self.index, self.next_attempt = 0, 0, -float("inf")
      return self.status()
    if self.proc is not None:
      code = self.proc.poll()
      if code is None:
        alive = now - self.started_at
        if alive >= CONNECTED_AFTER_S and not self.connected_logged:
          self.connected_logged = True
          audit("connected", root=self.root, relay=self.server.name)
        if alive >= STABLE_AFTER_S:
          self.failures = 0
        return self.status()
      # Tunnel ended: try the next relay after a growing pause.
      audit("tunnel_exit", root=self.root, relay=self.server.name, code=code)
      self.proc = None
      self._stop_helper()
      self.failures += 1
      self.index = (self.index + 1) % len(self.config.servers)
      self.next_attempt = now + BACKOFF_S[min(self.failures, len(BACKOFF_S)) - 1]
    if now >= self.next_attempt:
      if not device_key(self.root).is_file():
        return {"state": "no_device_key", "relay": None, "failures": self.failures}
      try:
        self._start()
      except OSError as error:
        audit("spawn_failed", root=self.root, relay=self.server.name, error=type(error).__name__)
        self.proc = None
        self._stop_helper()
        self.failures += 1
        self.index = (self.index + 1) % len(self.config.servers)
        self.next_attempt = now + BACKOFF_S[min(self.failures, len(BACKOFF_S)) - 1]
    return self.status()


def generate_device_key(root: Path | None = None, comment: str = "comma-diag") -> Path:
  key = device_key(root)
  if key.exists():
    return key
  key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
  subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(key)],
                 check=True, timeout=30, stdin=subprocess.DEVNULL)
  if os.name == "posix":
    key.chmod(0o600)
  return key
