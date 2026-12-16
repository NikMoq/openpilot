"""Paths and the owner-written relay configuration (config.json)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from openpilot.sunnypilot.diag.protocols import TransportError, validate_transport

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 64 * 1024
# One full `setup_relay.sh export` with a CDN domain is 10 routes (5 Xray + 3 CDN + Hysteria2 + SSH);
# room for two such servers plus extra ladder steps (e.g. a whitelisted relay).
MAX_SERVERS = 24
_HOST = re.compile(r"\A(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z")
_IPV4 = re.compile(r"\A(?:\d{1,3}\.){3}\d{1,3}\Z")
_USER = re.compile(r"\A[a-z_][a-z0-9_-]{0,31}\Z")
_NAME = re.compile(r"\A[A-Za-z0-9_.-]{1,32}\Z")
_HOST_KEY = re.compile(r"\A(ssh-ed25519|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|ssh-rsa) [A-Za-z0-9+/]{40,1024}={0,3}\Z")


def diag_root() -> Path:
  override = os.environ.get("DIAG_ROOT")
  if override:
    return Path(override)
  if os.path.isfile("/TICI"):  # comma 3 / AGNOS (and compatible clones)
    return Path("/data/diag")
  return Path.home() / ".comma" / "diag"


def private_dir(root: Path | None = None) -> Path:
  return (root or diag_root()) / "private"


def ensure_dirs(root: Path | None = None) -> Path:
  root = root or diag_root()
  for path, mode in ((root, 0o700), (private_dir(root), 0o700), (root / "bundles", 0o700)):
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    if os.name == "posix":
      path.chmod(mode)
  return root


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
  descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
  try:
    with os.fdopen(descriptor, "wb") as stream:
      stream.write(data)
      stream.flush()
      os.fsync(stream.fileno())
    os.replace(temporary, path)
  finally:
    if temporary.exists():
      temporary.unlink()


class ConfigError(ValueError):
  pass


@dataclass(frozen=True)
class RelayServer:
  """One relay endpoint. proxy_command lets a local obfuscating client (WSS,
  VLESS/Reality SOCKS, ...) carry the same SSH connection without code changes."""
  name: str
  host: str
  port: int
  user: str
  remote_port: int
  host_key: str
  proxy_command: str | None = None
  # Obfuscating transport (protocols.validate_transport); SSH then targets the
  # relay's own sshd (host/port as seen from the server, usually 127.0.0.1:22).
  transport: dict | None = None


@dataclass(frozen=True)
class DiagConfig:
  servers: tuple[RelayServer, ...]
  local_port: int = 22
  device_name: str = "comma"
  # Owner choice: keep the tunnel up whenever the device runs (remote development
  # while driving), instead of only during a time-limited session.
  always_on: bool = False
  egress: EgressConfig | None = None


EGRESS_ROUTES = ("updates", "osm")
ROUTE_MODES = ("direct", "bridge", "auto")


@dataclass(frozen=True)
class EgressConfig:
  """Device downloads through the bridge: per-destination route choice.

  relay names the transport-capable relay whose helper serves a local SOCKS5
  proxy; routes map a destination class to direct / bridge / auto (bridge when
  it is up, otherwise direct).
  """
  relay: str
  routes: tuple[tuple[str, str], ...]
  socks_port: int = 1088

  def route(self, name: str) -> str:
    return dict(self.routes).get(name, "direct")


def _port(value, field):
  if type(value) is not int or not 1 <= value <= 65535:
    raise ConfigError(f"{field} must be a TCP port")
  return value


def parse_config(payload) -> DiagConfig:
  if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
    raise ConfigError("unsupported diag config schema")
  raw_servers = payload.get("servers")
  if not isinstance(raw_servers, list) or not 1 <= len(raw_servers) <= MAX_SERVERS:
    raise ConfigError(f"servers must list 1..{MAX_SERVERS} relays")
  servers, names = [], set()
  for item in raw_servers:
    if not isinstance(item, dict):
      raise ConfigError("invalid relay entry")
    name, host, user, key = item.get("name"), item.get("host"), item.get("user"), item.get("host_key")
    if not isinstance(name, str) or not _NAME.match(name) or name in names:
      raise ConfigError("relay name must be unique [A-Za-z0-9_.-]{1,32}")
    if not isinstance(host, str) or not (_HOST.match(host) or _IPV4.match(host)):
      raise ConfigError(f"{name}: invalid host")
    if not isinstance(user, str) or not _USER.match(user):
      raise ConfigError(f"{name}: invalid user")
    if not isinstance(key, str) or not _HOST_KEY.match(key.strip()):
      raise ConfigError(f"{name}: host_key must be the pinned server public key")
    proxy = item.get("proxy_command")
    if proxy is not None and (not isinstance(proxy, str) or not 1 <= len(proxy) <= 512 or any(c in proxy for c in "\r\n\0")):
      raise ConfigError(f"{name}: invalid proxy_command")
    transport = item.get("transport")
    if transport is not None:
      if proxy is not None:
        raise ConfigError(f"{name}: use either transport or proxy_command")
      try:
        transport = validate_transport(transport)
      except TransportError as error:
        raise ConfigError(f"{name}: {error}") from None
    servers.append(RelayServer(name, host, _port(item.get("port", 22), f"{name}.port"), user,
                               _port(item.get("remote_port"), f"{name}.remote_port"), key.strip(), proxy, transport))
    names.add(name)
  device = payload.get("device_name", "comma")
  if not isinstance(device, str) or not _NAME.match(device):
    raise ConfigError("invalid device_name")
  always_on = payload.get("always_on", False)
  if type(always_on) is not bool:
    raise ConfigError("always_on must be true or false")
  return DiagConfig(tuple(servers), _port(payload.get("local_port", 22), "local_port"), device, always_on,
                    _parse_egress(payload.get("egress"), servers))


def _parse_egress(raw, servers) -> EgressConfig | None:
  if raw is None:
    return None
  if not isinstance(raw, dict):
    raise ConfigError("egress must be an object")
  relay = raw.get("relay")
  server = next((s for s in servers if s.name == relay), None)
  if server is None or server.transport is None:
    raise ConfigError("egress.relay must name a relay with a transport")
  routes = raw.get("routes", {})
  if not isinstance(routes, dict) or any(k not in EGRESS_ROUTES or v not in ROUTE_MODES for k, v in routes.items()):
    raise ConfigError(f"egress.routes: keys {EGRESS_ROUTES}, values {ROUTE_MODES}")
  port = _port(raw.get("socks_port", 1088), "egress.socks_port")
  return EgressConfig(relay, tuple(sorted(routes.items())), port)


def config_to_payload(config: DiagConfig) -> dict:
  servers = []
  for server in config.servers:
    item = {"name": server.name, "host": server.host, "port": server.port, "user": server.user,
            "remote_port": server.remote_port, "host_key": server.host_key}
    if server.proxy_command:
      item["proxy_command"] = server.proxy_command
    if server.transport:
      item["transport"] = dict(server.transport)
    servers.append(item)
  payload = {"schema_version": SCHEMA_VERSION, "device_name": config.device_name, "local_port": config.local_port,
             "always_on": config.always_on, "servers": servers}
  if config.egress is not None:
    payload["egress"] = {"relay": config.egress.relay, "routes": dict(config.egress.routes),
                         "socks_port": config.egress.socks_port}
  return payload


def config_stamp(root: Path | None = None):
  try:
    stat = ((root or diag_root()) / "config.json").stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino
  except OSError:
    return None


def load_config(root: Path | None = None) -> DiagConfig:
  path = (root or diag_root()) / "config.json"
  try:
    if path.is_symlink() or path.stat().st_size > MAX_CONFIG_BYTES:
      raise ConfigError("config.json must be a regular file under 64 KiB")
    payload = json.loads(path.read_text(encoding="utf-8"))
  except FileNotFoundError:
    raise ConfigError("config.json not found") from None
  except (OSError, ValueError) as error:
    raise ConfigError(f"config.json unreadable: {type(error).__name__}") from None
  return parse_config(payload)


EXAMPLE_CONFIG = {
  "schema_version": SCHEMA_VERSION,
  "device_name": "mrone",
  "local_port": 22,
  "always_on": False,
  "servers": [
    {"name": "ru-direct", "host": "diag.example.ru", "port": 443, "user": "tunnel", "remote_port": 22001,
     "host_key": "ssh-ed25519 REPLACE_WITH_SERVER_HOST_KEY_FROM_ssh-keyscan_AAAAAAAAAAAAAAAAAAAA"},
    {"name": "eu-reality", "host": "diag.example.eu", "port": 22, "user": "tunnel", "remote_port": 22001,
     "host_key": "ssh-ed25519 REPLACE_WITH_SERVER_HOST_KEY_FROM_ssh-keyscan_AAAAAAAAAAAAAAAAAAAA",
     "proxy_command": "nc -X 5 -x 127.0.0.1:1080 %h %p"},
  ],
}
