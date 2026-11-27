"""Reverse SSH tunnel ladder to owner relays.

The device dials out (works behind phone-hotspot/CGNAT NAT) and exposes its
local sshd on the relay's loopback only. End-to-end authentication stays
SSH: the relay host key is pinned, the device key is private to the device and
the owner logs in with their own key. Relays are tried in configured order; a
relay's proxy_command can carry the same SSH over an obfuscating local client.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

from openpilot.sunnypilot.diag.config import DiagConfig, RelayServer, atomic_write, private_dir
from openpilot.sunnypilot.diag.session import audit

CONNECTED_AFTER_S = 10.  # ExitOnForwardFailure: alive this long == forwarding established
STABLE_AFTER_S = 120.    # resets the failure backoff
BACKOFF_S = (5., 10., 30., 60., 120.)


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


def ssh_command(server: RelayServer, config: DiagConfig, root: Path | None = None) -> list[str]:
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
  if server.proxy_command:
    command += ["-o", f"ProxyCommand={server.proxy_command}"]
  return command + [f"{server.user}@{server.host}"]


class TunnelSupervisor:
  def __init__(self, config: DiagConfig, root: Path | None = None, *, spawn=None, clock=time.monotonic):
    self.config, self.root = config, root
    self._spawn = spawn or (lambda command: subprocess.Popen(
      command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True))
    self._clock = clock
    self.index = 0
    self.failures = 0
    self.proc = None
    self.started_at = None
    self.next_attempt = -float("inf")
    self.connected_logged = False

  @property
  def server(self) -> RelayServer:
    return self.config.servers[self.index]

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
    self.proc = self._spawn(ssh_command(server, self.config, self.root))
    self.started_at = self._clock()
    self.connected_logged = False
    audit("connecting", root=self.root, relay=server.name)

  def stop(self) -> None:
    proc, self.proc = self.proc, None
    if proc is None:
      return
    if proc.poll() is None:
      try:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=5)
      except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
      except OSError:
        pass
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
        self.failures += 1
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
