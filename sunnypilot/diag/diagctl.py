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
  python -m openpilot.sunnypilot.diag.diagctl update waze [--parked] [--reboot]
  python -m openpilot.sunnypilot.diag.diagctl rollback [--parked] [--reboot]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import replace
from pathlib import Path

from openpilot.sunnypilot.diag import bundle as diag_bundle
from openpilot.sunnypilot.diag import devops
from openpilot.sunnypilot.diag.config import (EXAMPLE_CONFIG, ConfigError, DiagConfig, RelayServer, atomic_write, config_to_payload,
                                              diag_root, ensure_dirs, load_config, parse_config)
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


def normalize_host_key(text: str) -> str:
  """Accept a bare key or a full ssh-keyscan line ("host ssh-ed25519 AAAA...")."""
  tokens = text.split()
  for index, token in enumerate(tokens[:-1]):
    if token.startswith(("ssh-", "ecdsa-")):
      return f"{token} {tokens[index + 1]}"
  return text.strip()


def setup(args, root: Path) -> int:
  ensure_dirs(root)
  server = RelayServer(args.name, args.host, args.port, args.user, args.remote_port, normalize_host_key(args.host_key),
                       args.proxy_command)
  existing = None
  if args.add:
    try:
      existing = load_config(root)
    except ConfigError:
      existing = None
  if existing is not None:
    servers = tuple(s for s in existing.servers if s.name != server.name) + (server,)
    config = replace(existing, servers=servers, always_on=args.always_on or existing.always_on,
                     local_port=args.local_port if args.local_port is not None else existing.local_port)
  else:
    config = DiagConfig((server,), local_port=args.local_port if args.local_port is not None else 22,
                        device_name=args.device_name, always_on=args.always_on)
  payload = config_to_payload(config)
  try:
    parse_config(payload)
  except ConfigError as error:
    print(f"Ошибка: {error}")
    return 1
  atomic_write(root / "config.json", (json.dumps(payload, indent=2) + "\n").encode())
  key = generate_device_key(root, comment=f"comma-diag-{config.device_name}")
  public = key.with_suffix(".pub").read_text().strip()
  audit("setup", root=root, relay=server.name, always_on=config.always_on)
  if args.home_key:
    added = authorize_home_key(args.home_key)
    print("Домашний ключ добавлен в SSH-ключи устройства" if added else "Домашний ключ уже есть на устройстве")
  print(f"Настройки записаны: {root / 'config.json'} (always_on={config.always_on})")
  print("\nНа сервере выполните (добавит ключ устройства с ограничениями):")
  print(f'  sudo bash setup_relay.sh add-device "{public}" {server.remote_port}')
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
  conf.add_argument("--host", required=True)
  conf.add_argument("--host-key", required=True, help='ключ сервера: "ssh-ed25519 AAAA..." (ssh-keyscan)')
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
