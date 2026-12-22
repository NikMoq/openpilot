#!/usr/bin/env python3
"""Owner CLI for the remote diagnostics channel (the future UI menu uses the same calls).

  python -m openpilot.sunnypilot.diag.diagctl init      # пример config.json
  python -m openpilot.sunnypilot.diag.diagctl keygen    # ключ устройства + строка для сервера
  python -m openpilot.sunnypilot.diag.diagctl check     # проверить config.json
  python -m openpilot.sunnypilot.diag.diagctl enable 4h # включить канал на 1h / 4h / 24h
  python -m openpilot.sunnypilot.diag.diagctl disable
  python -m openpilot.sunnypilot.diag.diagctl status
  python -m openpilot.sunnypilot.diag.diagctl bundle    # собрать пакет диагностики
  python -m openpilot.sunnypilot.diag.diagctl setup --host H --host-key "ssh-ed25519 AAAA..." [--always-on]
  python -m openpilot.sunnypilot.diag.diagctl live      # быстрый снимок состояния (в дороге)
  python -m openpilot.sunnypilot.diag.diagctl vpn https://...  # VPN-подписка (или QR подписки камере водителя)
  python -m openpilot.sunnypilot.diag.diagctl nav to "Москва, Тверская 1" # маршрут: адрес или "55.75, 37.61"; nav clear | status
  python -m openpilot.sunnypilot.diag.diagctl nav token pk...      # свой ключ Mapbox (без него - OSRM)
  python -m openpilot.sunnypilot.diag.diagctl update waze [--parked] [--reboot]
  python -m openpilot.sunnypilot.diag.diagctl rollback [--parked] [--reboot]
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
import sys
import urllib.parse
from dataclasses import replace
from pathlib import Path

from openpilot.sunnypilot.diag import bundle as diag_bundle
from openpilot.sunnypilot.diag import devops, qrformat, subscription
from openpilot.sunnypilot.diag.config import (EGRESS_ROUTES, EXAMPLE_CONFIG, ROUTE_MODES, ConfigError, DiagConfig, RelayServer,
                                              atomic_write, config_to_payload, diag_root, ensure_dirs, load_config, parse_config,
                                              private_dir)
from openpilot.sunnypilot.diag.protocols import SUBSCRIPTION
from openpilot.sunnypilot.diag.session import audit, disable, enable, session_remaining_s
from openpilot.sunnypilot.diag.transport import device_key, generate_device_key

DURATIONS = {"1h": 3600, "4h": 4 * 3600, "24h": 24 * 3600}
_PUBLIC_KEY = re.compile(r"\A(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/]{40,1024}={0,3}( [^\r\n]{0,100})?\Z")


def server_authorized_line(public_key: str, remote_port: int) -> str:
  """authorized_keys line for the relay's tunnel user: port forwarding to one loopback port only."""
  return f'restrict,port-forwarding,permitlisten="127.0.0.1:{remote_port}",command="/bin/false" {public_key.strip()}'


def authorize_home_key(public_key: str, params_dir: Path | None = None) -> bool:
  """Add the owner's home key to the device's SSH keys (GithubSshKeys param file) once."""
  public_key = public_key.strip()
  if not _PUBLIC_KEY.match(public_key):
    raise ValueError("home key must be an OpenSSH public key line")
  path = (params_dir or diag_bundle._params_dir()) / "GithubSshKeys"
  try:
    current = path.read_text(encoding="utf-8")
  except FileNotFoundError:
    current = ""
  material = " ".join(public_key.split()[:2])
  if any(" ".join(line.split()[:2]) == material for line in current.splitlines()):
    return False
  atomic_write(path, (current.rstrip("\n") + ("\n" if current.strip() else "") + public_key + "\n").encode(), 0o644)
  return True


def ensure_ssh_enabled(params_dir: Path | None = None) -> bool:
  """The tunnel only reaches the device's sshd if SSH is switched on (Settings → Developer → SSH)."""
  path = (params_dir or diag_bundle._params_dir()) / "SshEnabled"
  if not path.parent.is_dir():
    return False  # not a device (PC tools/tests): nothing to switch
  try:
    if path.read_bytes().strip() == b"1":
      return False
  except OSError:
    pass
  try:
    atomic_write(path, b"1", 0o644)
  except OSError:
    return False  # the owner can still switch SSH on in the menu
  return True


def normalize_host_key(text: str) -> str:
  """Accept a bare key or a full ssh-keyscan line ("host ssh-ed25519 AAAA...")."""
  tokens = text.split()
  for index, token in enumerate(tokens[:-1]):
    if token.startswith(("ssh-", "ecdsa-")):
      return f"{token} {tokens[index + 1]}"
  return text.strip()


LADDER = ("vless-reality", "hysteria2", "vless-xhttp", "vless-grpc", "vless-ws", "shadowsocks")


def relays_from_import(blob: str, remote_port: int) -> list[RelayServer]:
  """Relays from `setup_relay.sh export`: every transport, most robust first, plain SSH last."""
  try:
    data = json.loads(base64.b64decode(blob.strip(), validate=True))
  except (ValueError, binascii.Error):
    raise ConfigError("import string is not valid base64 JSON") from None
  if not isinstance(data, dict) or data.get("v") != 1 or not isinstance(data.get("transports"), list):
    raise ConfigError("unsupported import string")
  name, user = data.get("name", "vps"), data.get("user", "tunnel")
  host_key = normalize_host_key(str(data.get("host_key", "")))
  relays = []
  ordered = sorted(data["transports"], key=lambda t: (bool(isinstance(t, dict) and t.get("cdn")),
                                                     LADDER.index(t["protocol"]) if isinstance(t, dict) and t.get("protocol") in LADDER else 99))
  for raw in ordered:
    if not isinstance(raw, dict):
      raise ConfigError("invalid transport entry")
    label = f"{name}-{raw.get('protocol')}" + ("-cdn" if raw.get("cdn") else "")
    transport = {key: value for key, value in raw.items() if key != "cdn"}
    relays.append(RelayServer(label[:32], "127.0.0.1", 22, user, remote_port, host_key, None, transport))
  address, ssh_port = data.get("address"), data.get("ssh_port", 22)
  if address:
    relays.append(RelayServer(f"{name}-ssh"[:32], address, ssh_port, user, remote_port, host_key))
  return relays


def set_route(root: Path, target: str | None, mode: str, relay: str | None = None, source: str = "cli") -> tuple[str, dict]:
  """Write the download route of one destination (updates / osm). ConfigError leaves config.json untouched.

  The bridge uses the first relay with a transport (the ladder's first choice, e.g. the VPN route).
  """
  config = load_config(root)
  egress = config.egress
  relay = relay or (egress.relay if egress else next((s.name for s in config.servers if s.transport), None))
  if relay is None:
    raise ConfigError("нет сервера с транспортом для моста: добавьте его через setup --import")
  routes = dict(egress.routes) if egress else {}
  if target:
    routes[target] = mode
  payload = config_to_payload(config)
  payload["egress"] = {"relay": relay, "routes": routes, "socks_port": egress.socks_port if egress else 1088}
  parse_config(payload)
  atomic_write(root / "config.json", (json.dumps(payload, indent=2) + "\n").encode())
  audit("route_config", root=root, relay=relay, source=source, **{f"route_{k}": v for k, v in routes.items()})
  return relay, routes


ROUTE_REQUEST = "route_request.json"  # written by the device screen (developer panel), applied by diagd


def _bridge_relay(root: Path, via: str | None) -> str | None:
  """Relay for the download bridge: "vpn" = the VPN route, "server" = our own server's first transport."""
  if via not in ("vpn", "server"):
    return None
  servers = load_config(root).servers
  is_vpn = lambda s: bool(s.transport and s.transport["protocol"] == SUBSCRIPTION)  # noqa: E731
  pick = next((s for s in servers if s.transport and is_vpn(s) == (via == "vpn")), None)
  if pick is None:
    raise ConfigError("нет маршрута " + ("через VPN" if via == "vpn" else "через сервер"))
  return pick.name


def apply_route_request(root: Path) -> str | None:
  """Apply and remove a choice made on the device screen: "route" (config.json changed), "vpn" (subscription
  settings changed) or None.

    {"target": "updates"|"osm", "mode": "direct"|"bridge"|"auto", "via": "vpn"|"server"|""}
    {"target": "vpn", "refresh_h": 1|3|6|12|24} or {"target": "vpn", "refresh_now": true}
  """
  path = root / ROUTE_REQUEST
  try:
    if path.stat().st_size > 1024:
      raise ValueError
    request = json.loads(path.read_text(encoding="utf-8"))
  except FileNotFoundError:
    return None
  except (OSError, ValueError):
    path.unlink(missing_ok=True)
    return None
  path.unlink(missing_ok=True)
  if not isinstance(request, dict):
    return None
  target, mode = request.get("target"), request.get("mode")
  if target == "vpn":
    hours = request.get("refresh_h")
    subscription.set_refresh(private_dir(root), hours if type(hours) is int else None, request.get("refresh_now") is True)
    audit("vpn_settings", root=root, source="ui", refresh_h=hours, refresh_now=request.get("refresh_now") is True)
    return "vpn"
  if target not in EGRESS_ROUTES or mode not in ROUTE_MODES:
    return None
  try:
    set_route(root, target, mode, relay=_bridge_relay(root, request.get("via")), source="ui")
  except ConfigError as error:
    audit("route_failed", root=root, target=target, error=str(error)[:80])
    return None
  return "route"


def route(args, root: Path) -> int:
  try:
    relay, routes = set_route(root, args.target, args.mode, args.relay)
  except ConfigError as error:
    print(f"Ошибка: {error}")
    return 1
  print(f"Мост: {relay}; маршруты: " + (", ".join(f"{k}={v}" for k, v in sorted(routes.items())) or "все напрямую"))
  return 0


VPN_SUFFIX = "-vpn"


def with_vpn_routes(servers: tuple[RelayServer, ...]) -> tuple[RelayServer, ...]:
  """Put a VPN-subscription route in front for every relay reachable on a public SSH address.

  The VPN provider keeps entry servers that pass operator whitelists; SSH (relay host key pinned)
  then goes through it to the relay's public sshd. Our own transports stay as the next steps.
  """
  plain = [s for s in servers if not s.name.endswith(VPN_SUFFIX)]
  vpn = []
  for server in plain:
    if server.transport is None and server.proxy_command is None and server.host not in ("127.0.0.1", "localhost"):
      base = server.name[:-len("-ssh")] if server.name.endswith("-ssh") else server.name
      vpn.append(replace(server, name=(base[:32 - len(VPN_SUFFIX)] + VPN_SUFFIX), transport={"protocol": SUBSCRIPTION}))
  return tuple(vpn) + tuple(plain)


def without_vpn_routes(servers: tuple[RelayServer, ...]) -> tuple[RelayServer, ...]:
  return tuple(s for s in servers if not (s.transport and s.transport["protocol"] == SUBSCRIPTION))


def subscription_url(root: Path) -> str | None:
  return subscription.load_state(private_dir(root)).get("url")


def subscription_from_qr(payload: bytes) -> str | None:
  """A VPN subscription QR is just its URL; None when the code is something else."""
  try:
    text = payload.decode("utf-8").strip()
  except UnicodeDecodeError:
    return None
  if not text.lower().startswith(("https://", "http://")):
    return None
  try:
    return subscription.valid_url(text)
  except subscription.SubscriptionError as error:
    raise ConfigError(f"QR: {error}") from None


def subscription_summary(root: Path, url: str) -> dict:
  """Confirmation screen data (no secrets: the URL path is the account token, only the host is shown)."""
  try:
    servers = load_config(root).servers
  except ConfigError:
    servers = ()
  return {"name": "VPN-подписка", "address": urllib.parse.urlsplit(url).hostname or "",
          "routes": len(with_vpn_routes(servers)), "transports": [SUBSCRIPTION]}


def apply_subscription(root: Path, url: str | None) -> DiagConfig | None:
  """Store the subscription (None removes it) and rebuild VPN routes; config stays None without relays."""
  ensure_dirs(root)
  private = private_dir(root)
  if url is None:
    subscription.state_path(private).unlink(missing_ok=True)
  else:
    subscription.set_url(private, url)
  try:
    config = load_config(root)
  except ConfigError:
    audit("vpn_subscription", root=root, set=url is not None, relays=0)
    return None
  servers = with_vpn_routes(config.servers) if url is not None else without_vpn_routes(config.servers)
  config = replace(config, servers=servers)
  if config.egress is not None and all(s.name != config.egress.relay for s in servers):
    config = replace(config, egress=None)
  payload = config_to_payload(config)
  parse_config(payload)
  atomic_write(root / "config.json", (json.dumps(payload, indent=2) + "\n").encode())
  audit("vpn_subscription", root=root, set=url is not None, relays=len(servers))
  return config


def vpn(args, root: Path) -> int:
  if args.off:
    apply_subscription(root, None)
    print("VPN-подписка удалена")
    return 0
  if args.url:
    try:
      config = apply_subscription(root, args.url)
    except (subscription.SubscriptionError, ConfigError) as error:
      print(f"Ошибка: {error}")
      return 1
    if config is None or not any(s.name.endswith(VPN_SUFFIX) for s in config.servers):
      print("Подписка сохранена. Добавьте сервер с открытым SSH (setup --import / QR сервера) — маршрут через VPN появится сам.")
    else:
      print("Подписка сохранена; маршруты через VPN: " + ", ".join(s.name for s in config.servers if s.name.endswith(VPN_SUFFIX)))
    print("Список серверов загрузится и проверится автоматически, когда канал включён.")
    return 0
  state = subscription.load_state(private_dir(root))
  if not state.get("url"):
    print("VPN-подписка не задана")
    return 1
  nodes = subscription.candidates(state)
  error = f"; ошибка: {state['error']}" if state.get("error") else ""
  host, total = urllib.parse.urlsplit(state["url"]).hostname, len(state.get("links", []))
  print(f"Подписка: {host}; серверов в списке: {total}; отобрано: {len(nodes)}{error}")
  for node in nodes:
    print(f"  {node['name'] or '-'}: {node['outbound']['protocol']} {node['address']}:{node['port']}")
  return 0


def nav(args, root: Path, params=None) -> int:
  from openpilot.selfdrive.navigation import providers
  if args.action == "token":
    if args.value is not None and not re.fullmatch(r"pk\.[\w.-]{20,300}", args.value):
      print("Ошибка: нужен публичный ключ Mapbox (pk....)")
      return 1
    providers.save_token(args.value, root)
    print("Ключ Mapbox сохранён" if args.value else "Ключ Mapbox удалён, маршруты строит OSRM")
    return 0
  if params is None:
    from openpilot.common.params import Params
    params = Params()
  if args.action == "to":
    if not args.value:
      print("Ошибка: укажите адрес или координаты")
      return 1
    try:
      place = providers.find_address(args.value)
    except OSError as error:
      print(f"Ошибка: {error}")
      return 1
    if place is None:
      print("Адрес не найден")
      return 1
    params.put("NavDestination", place)
    print(f"Маршрут: {place['name']} ({place['latitude']:.5f}, {place['longitude']:.5f})")
  elif args.action == "clear":
    params.remove("NavDestination")
    print("Маршрут сброшен")
  destination = params.get("NavDestination")
  print(f"Навигация {'включена' if params.get_bool('NavigationEnabled') else 'выключена'}; "
        f"маршруты: {'Mapbox' if providers.read_token(root) else 'OSRM'}; цель: {(destination or {}).get('name', 'нет')}")
  return 0


AUTO_PORT_BASE, AUTO_PORT_SPAN = 22100, 900   # 22001/22002 stay with the first two cars set up by hand


def auto_remote_port(public_key: str) -> int:
  """The tunnel port of a device set up by QR: taken from its own key, so every new comma gets its own
  port without anyone choosing one (setup_relay.sh add-device refuses a port another key already holds)."""
  parts = public_key.split()
  material = parts[1] if len(parts) > 1 else public_key.strip()
  return AUTO_PORT_BASE + int(hashlib.sha256(material.encode()).hexdigest(), 16) % AUTO_PORT_SPAN


def add_device_command(public_key: str, remote_port: int) -> str:
  return f'sudo bash setup_relay.sh add-device "{public_key}" {remote_port}'


def apply_servers(root: Path, new_servers: tuple[RelayServer, ...], *, add: bool, always_on: bool, local_port: int | None = None,
                  device_name: str = "mrone", source: str = "cli", params_dir: Path | None = None) -> tuple[DiagConfig, str]:
  """Write config.json with new relays (replacing same-named ones when add) and ensure the device key.

  Returns (config, device public key). ConfigError leaves config.json untouched.
  """
  ensure_dirs(root)
  existing = None
  if add:
    try:
      existing = load_config(root)
    except ConfigError:
      existing = None
  if existing is not None:
    names = {s.name for s in new_servers}
    servers = tuple(s for s in existing.servers if s.name not in names) + new_servers
    config = replace(existing, servers=servers, always_on=always_on or existing.always_on,
                     local_port=local_port if local_port is not None else existing.local_port)
  else:
    config = DiagConfig(new_servers, local_port=local_port if local_port is not None else 22, device_name=device_name,
                        always_on=always_on)
  if subscription_url(root):
    config = replace(config, servers=with_vpn_routes(config.servers))
  payload = config_to_payload(config)
  parse_config(payload)
  atomic_write(root / "config.json", (json.dumps(payload, indent=2) + "\n").encode())
  key = generate_device_key(root, comment=f"comma-diag-{config.device_name}")
  public = key.with_suffix(".pub").read_text().strip()
  ssh_switched_on = ensure_ssh_enabled(params_dir)
  audit("setup", root=root, relay=new_servers[0].name, always_on=config.always_on, source=source, ssh_enabled=ssh_switched_on)
  return config, public


def export_line_from_qr(payload: bytes) -> str:
  """QR content -> v1 export line: the compact binary form (setup_relay.sh export --qr) or the text line itself."""
  if payload.startswith(qrformat.MAGIC):
    try:
      return qrformat.decode_to_export_line(payload)
    except qrformat.FormatError as error:
      raise ConfigError(f"QR: {error}") from None
  try:
    text = payload.decode("ascii").strip()
  except UnicodeDecodeError:
    raise ConfigError("QR does not contain relay settings") from None
  relays_from_import(text, 22001)
  return text


def import_summary(line: str, remote_port: int = 22001) -> dict:
  """Validated overview of an export line for the confirmation screen (no secrets)."""
  servers = tuple(relays_from_import(line, remote_port))
  parse_config(config_to_payload(DiagConfig(servers)))
  data = json.loads(base64.b64decode(line.strip(), validate=True))
  return {"name": str(data.get("name", ""))[:32], "address": str(data.get("address", ""))[:253], "routes": len(servers),
          "transports": [s.transport["protocol"] + ("-cdn" if s.name.endswith("-cdn") else "") if s.transport else "ssh" for s in servers]}


def setup(args, root: Path) -> int:
  ensure_dirs(root)
  if args.import_blob:
    try:
      new_servers = tuple(relays_from_import(args.import_blob, args.remote_port))
    except ConfigError as error:
      print(f"Ошибка: {error}")
      return 1
  else:
    if not args.host or not args.host_key:
      print("Нужно --host и --host-key, либо --import")
      return 1
    new_servers = (RelayServer(args.name, args.host, args.port, args.user, args.remote_port, normalize_host_key(args.host_key),
                               args.proxy_command),)
  server = new_servers[0]
  try:
    config, public = apply_servers(root, new_servers, add=args.add, always_on=args.always_on, local_port=args.local_port,
                                   device_name=args.device_name)
  except ConfigError as error:
    print(f"Ошибка: {error}")
    return 1
  if args.home_key:
    added = authorize_home_key(args.home_key)
    print("Домашний ключ добавлен в SSH-ключи устройства" if added else "Домашний ключ уже есть на устройстве")
  print(f"Настройки записаны: {root / 'config.json'} (always_on={config.always_on}); серверов: {len(config.servers)}")
  for relay in new_servers:
    print(f"  {relay.name}: " + (relay.transport["protocol"] if relay.transport else f"ssh {relay.host}:{relay.port}"))
  print("\nНа сервере выполните (добавит ключ устройства с ограничениями):")
  print("  " + add_device_command(public, server.remote_port))
  print("\nили вручную в ~tunnel/.ssh/authorized_keys:\n  " + server_authorized_line(public, server.remote_port))
  return 0


def main(argv=None, root: Path | None = None) -> int:
  parser = argparse.ArgumentParser(prog="diagctl", description="Диагностический канал comma")
  sub = parser.add_subparsers(dest="command", required=True)
  sub.add_parser("init")
  sub.add_parser("keygen")
  sub.add_parser("check")
  on = sub.add_parser("enable")
  on.add_argument("duration", choices=sorted(DURATIONS))
  sub.add_parser("disable")
  sub.add_parser("status")
  sub.add_parser("bundle")
  sub.add_parser("live")
  conf = sub.add_parser("setup")
  conf.add_argument("--import", dest="import_blob", default=None, help="строка из setup_relay.sh export (все транспорты)")
  conf.add_argument("--host", default=None)
  conf.add_argument("--host-key", default=None, help='ключ сервера: "ssh-ed25519 AAAA..." (ssh-keyscan)')
  conf.add_argument("--port", type=int, default=443)
  conf.add_argument("--user", default="tunnel")
  conf.add_argument("--remote-port", type=int, default=22001)
  conf.add_argument("--local-port", type=int, default=None, help="порт sshd на устройстве (по умолчанию 22)")
  conf.add_argument("--name", default="relay1")
  conf.add_argument("--device-name", default="mrone")
  conf.add_argument("--proxy-command", default=None)
  conf.add_argument("--always-on", action="store_true", help="канал поднят всегда, пока comma работает")
  conf.add_argument("--add", action="store_true", help="добавить сервер к существующим")
  conf.add_argument("--home-key", default=None, help="публичный ключ вашего ПК для входа на устройство")
  vp = sub.add_parser("vpn", help="VPN-подписка: автоматический выбор быстрого сервера для канала")
  vp.add_argument("url", nargs="?", default=None, help="ссылка подписки (https://...); без аргумента — состояние")
  vp.add_argument("--off", action="store_true", help="удалить подписку и маршруты через VPN")
  rt = sub.add_parser("route", help="маршрут загрузок: напрямую / через мост / авто")
  rt.add_argument("target", nargs="?", choices=("updates", "osm"))
  rt.add_argument("mode", nargs="?", choices=("direct", "bridge", "auto"), default="auto")
  rt.add_argument("--relay", default=None, help="сервер с транспортом для моста")
  nv = sub.add_parser("nav", help="навигация: цель, сброс, ключ Mapbox")
  nv.add_argument("action", nargs="?", choices=("to", "clear", "status", "token"), default="status")
  nv.add_argument("value", nargs="?", default=None, help="адрес, координаты или ключ")
  for name in ("update", "rollback"):
    cmd = sub.add_parser(name)
    if name == "update":
      cmd.add_argument("branch")
    cmd.add_argument("--parked", action="store_true", help="подтверждаю: машина стоит")
    cmd.add_argument("--reboot", action="store_true", help="перезагрузить после переключения")
  args = parser.parse_args(argv)
  root = root or diag_root()

  if args.command == "setup":
    return setup(args, root)
  if args.command == "route":
    return route(args, root)
  if args.command == "nav":
    return nav(args, root)
  if args.command == "vpn":
    return vpn(args, root)
  if args.command == "live":
    print(json.dumps(devops.live_snapshot(root=root), ensure_ascii=False, indent=2))
    return 0
  if args.command in ("update", "rollback"):
    try:
      if args.command == "update":
        result = devops.update(args.branch, parked=args.parked, reboot=args.reboot, root=root)
      else:
        result = devops.rollback(parked=args.parked, reboot=args.reboot, root=root)
    except devops.GuardError as error:
      print(f"Отказ: {error}")
      return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not args.reboot:
      print("Перезагрузите устройство, чтобы запустить новую версию (или повторите с --reboot)")
    return 0

  if args.command == "init":
    ensure_dirs(root)
    path = root / "config.json"
    if path.exists():
      print(f"{path} уже существует, не перезаписываю")
      return 1
    atomic_write(path, (json.dumps(EXAMPLE_CONFIG, indent=2) + "\n").encode())
    print(f"Создан пример {path}. Замените хосты и host_key (ssh-keyscan -t ed25519 <сервер>).")
    return 0
  if args.command == "keygen":
    ensure_dirs(root)
    key = generate_device_key(root)
    public = key.with_suffix(".pub").read_text().strip()
    print("Публичный ключ устройства:\n" + public)
    try:
      ports = sorted({server.remote_port for server in load_config(root).servers})
    except ConfigError:
      ports = [22001]
    print("\nНа сервере в ~tunnel/.ssh/authorized_keys:")
    for port in ports:
      print(server_authorized_line(public, port))
    return 0
  if args.command == "check":
    try:
      config = load_config(root)
    except ConfigError as error:
      print(f"Ошибка конфигурации: {error}")
      return 1
    print(f"OK: {len(config.servers)} сервер(ов): " + ", ".join(server.name for server in config.servers))
    if not device_key(root).is_file():
      print("Нет ключа устройства: выполните diagctl keygen")
      return 1
    return 0
  if args.command == "enable":
    try:
      load_config(root)
    except ConfigError as error:
      print(f"Канал не включён: {error}")
      return 1
    enable(DURATIONS[args.duration], "cli", root=root)
    print(f"Канал включён на {args.duration}")
    return 0
  if args.command == "disable":
    disable("cli", root=root)
    print("Канал выключен")
    return 0
  if args.command == "status":
    try:
      status = json.loads((root / "status.json").read_text())
    except (OSError, ValueError):
      status = {"state": "not_running"}
    status["session_remaining_s"] = round(session_remaining_s(root))
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0
  if args.command == "bundle":
    print(diag_bundle.write_bundle(root))
    return 0
  return 2


if __name__ == "__main__":
  sys.exit(main())
