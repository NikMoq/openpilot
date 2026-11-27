"""Obfuscating transports, SOCKS ProxyCommand, import ladder and download routing (no network)."""
import base64
import json
import os
import socket
import struct
import threading
from dataclasses import replace

import pytest

import test_remote_diag  # also installs the openpilot.sunnypilot module stubs
from test_remote_diag import HOST_KEY, FakeProc, config_payload
from test_remote_diag import root as root  # fixture
from openpilot.sunnypilot.diag import diagctl, egress, protocols, session, socks_connect, transport
from openpilot.sunnypilot.diag.config import ConfigError, EgressConfig, load_config, parse_config

UUID = "206e8d94-a1fb-4044-8c6a-f5072da06e08"
PBK = "z32ePLzGEkxHza4XJfWu_wZbRbMEsXLS_gsAWNeAQSM"
PIN = "1a8b16d39a8d53f7f8d95703b490c4d470b32c56e1db1e5a5353b57b71fc37bf"
TRANSPORTS = [
  {"protocol": "vless-reality", "address": "203.0.113.7", "port": 443, "uuid": UUID, "sni": "www.microsoft.com",
   "public_key": PBK, "short_id": "a1b2c3d4e5f60718"},
  {"protocol": "vless-xhttp", "address": "203.0.113.7", "port": 8080, "uuid": UUID, "path": "/abc123", "tls": False},
  {"protocol": "vless-grpc", "address": "203.0.113.7", "port": 8082, "uuid": UUID, "service": "g0a1b2", "tls": False},
  {"protocol": "vless-ws", "address": "203.0.113.7", "port": 8081, "uuid": UUID, "path": "/def456", "tls": False},
  {"protocol": "shadowsocks", "address": "203.0.113.7", "port": 8388, "method": "2022-blake3-aes-128-gcm",
   "password": "c2VjcmV0c2VjcmV0c2VjcmV0"},
  {"protocol": "hysteria2", "address": "203.0.113.7", "port": 443, "auth": "a" * 48, "obfs": "b" * 48, "sni": "hy.test",
   "pin_sha256": PIN},
  {"protocol": "vless-ws", "cdn": True, "address": "cdn.example.com", "port": 443, "uuid": UUID, "path": "/def456",
   "tls": True, "host": "cdn.example.com"},
]


def test_bundled_binaries_match_manifest():
  import hashlib
  from pathlib import Path
  base = Path(__file__).resolve().parents[2] / "third_party" / "diag_transports"
  manifest = json.loads((base / "VERSIONS.json").read_text())
  for relative, meta in manifest["binaries"].items():
    data = (base / relative).read_bytes()
    assert hashlib.sha256(data).hexdigest() == meta["sha256"], relative
    assert data[:4] == b"\x7fELF" and data[18] == 0xB7  # ELF for AArch64 (e_machine 183)
  assert (base / "LICENSE.xray").is_file() and (base / "LICENSE.hysteria").is_file()


def blob(**changes):
  data = {"v": 1, "name": "vps", "address": "203.0.113.7", "user": "tunnel", "ssh_port": 22, "host_key": HOST_KEY,
          "transports": TRANSPORTS, **changes}
  return base64.b64encode(json.dumps(data).encode()).decode()


@pytest.mark.parametrize("raw", [t for t in TRANSPORTS if "cdn" not in t])
def test_every_protocol_validates_and_builds_a_client_config(raw):
  normalized = protocols.validate_transport(raw)
  config = protocols.client_config(normalized, 10801)
  if raw["protocol"] == "hysteria2":
    assert config["socks5"]["listen"] == "127.0.0.1:10801" and config["obfs"]["type"] == "salamander"
    assert config["tls"]["pinSHA256"] == PIN and config["server"] == "203.0.113.7:443"
    assert protocols.helper_command(normalized, "c.json")[1:] == ["client", "--disable-update-check", "-c", "c.json"]
    return
  inbound, outbound = config["inbounds"][0], config["outbounds"][0]
  assert inbound["listen"] == "127.0.0.1" and inbound["port"] == 10801 and inbound["protocol"] == "socks"
  stream = outbound["streamSettings"]
  if raw["protocol"] == "vless-reality":
    assert stream["security"] == "reality" and stream["realitySettings"]["publicKey"] == PBK
    assert outbound["settings"]["vnext"][0]["users"][0]["flow"] == "xtls-rprx-vision"
  elif raw["protocol"] == "shadowsocks":
    assert outbound["protocol"] == "shadowsocks" and outbound["settings"]["servers"][0]["method"].startswith("2022-")
  else:
    assert stream["security"] == "none" and stream["network"] in ("xhttp", "grpc", "ws")


@pytest.mark.parametrize("change", [{"protocol": "vmess"}, {"uuid": "nope"}, {"public_key": "x"}, {"port": 0},
                                    {"short_id": "zz"}, {"address": "bad host"}, {"fingerprint": "netscape"}])
def test_invalid_reality_parameters_are_rejected(change):
  with pytest.raises(protocols.TransportError):
    protocols.validate_transport({**TRANSPORTS[0], **change})


def test_cdn_tls_and_weak_shadowsocks_rules():
  cdn = protocols.validate_transport({k: v for k, v in TRANSPORTS[6].items() if k != "cdn"})
  stream = protocols.client_config(cdn, 1)["outbounds"][0]["streamSettings"]
  assert stream["security"] == "tls" and stream["tlsSettings"]["serverName"] == "cdn.example.com"
  assert stream["wsSettings"]["host"] == "cdn.example.com"
  with pytest.raises(protocols.TransportError):
    protocols.validate_transport({**TRANSPORTS[4], "method": "aes-256-gcm"})  # pre-2022 Shadowsocks is refused
  with pytest.raises(protocols.TransportError):
    protocols.validate_transport({**TRANSPORTS[1], "tls": True})  # TLS needs an SNI/host


def fake_socks_server(reply=0):
  listener = socket.socket()
  listener.bind(("127.0.0.1", 0))
  listener.listen(1)
  seen = {}

  def serve():
    conn, _ = listener.accept()
    with conn:
      assert conn.recv(3) == b"\x05\x01\x00"
      conn.sendall(b"\x05\x00")
      header = conn.recv(4)
      length = conn.recv(1)[0] if header[3] == 3 else None
      seen["host"] = conn.recv(length).decode() if length else socket.inet_ntoa(conn.recv(4))
      seen["port"] = struct.unpack(">H", conn.recv(2))[0]
      conn.sendall(b"\x05" + bytes([reply]) + b"\x00\x01" + b"\x7f\x00\x00\x01" + b"\x00\x16")
      if reply == 0:
        data = conn.recv(100)
        conn.sendall(data.upper())
  thread = threading.Thread(target=serve, daemon=True)
  thread.start()
  return listener, seen, thread


def test_socks_connect_negotiates_and_relays():
  listener, seen, thread = fake_socks_server()
  sock = socks_connect.socks5_connect("127.0.0.1", listener.getsockname()[1], "127.0.0.1", 22)
  sock.sendall(b"ssh-2.0")
  assert sock.recv(100) == b"SSH-2.0"
  sock.close()
  thread.join(2)
  listener.close()
  assert seen == {"host": "127.0.0.1", "port": 22}


def test_socks_connect_reports_refusal():
  listener, seen, thread = fake_socks_server(reply=2)
  with pytest.raises(socks_connect.SocksError):
    socks_connect.socks5_connect("127.0.0.1", listener.getsockname()[1], "relay.example", 22)
  thread.join(2)
  listener.close()
  assert seen["host"] == "relay.example"


def test_helper_waits_for_socks_and_stops(tmp_path):
  procs, ready = [], iter([False, False, True])
  helper = transport.Helper(protocols.validate_transport(TRANSPORTS[0]), 10800, tmp_path / "h.json",
                            spawn=lambda command: procs.append((command, FakeProc())) or procs[-1][1],
                            ready=lambda port: next(ready), sleep=lambda _s: None)
  helper.start()
  command, proc = procs[0]
  assert command[-2:] == ["-c", str(tmp_path / "h.json")] and helper.alive()
  assert json.loads((tmp_path / "h.json").read_text())["inbounds"][0]["port"] == 10800
  assert oct((tmp_path / "h.json").stat().st_mode & 0o777) == "0o600" or os.name != "posix"
  helper.stop()
  assert proc.signals and not helper.alive()
  dead = FakeProc()
  dead.code = 1
  failing = transport.Helper(protocols.validate_transport(TRANSPORTS[0]), 10800, tmp_path / "f.json",
                             spawn=lambda command: dead, ready=lambda port: False, sleep=lambda _s: None)
  with pytest.raises(OSError, match="exited"):
    failing.start()


def test_import_orders_ladder_and_supervisor_uses_helper(tmp_path, monkeypatch):
  relays = diagctl.relays_from_import(blob(), 22001)
  assert [r.name for r in relays] == ["vps-vless-reality", "vps-hysteria2", "vps-vless-xhttp", "vps-vless-grpc",
                                      "vps-vless-ws", "vps-shadowsocks", "vps-vless-ws-cdn", "vps-ssh"]
  assert relays[0].host == "127.0.0.1" and relays[0].port == 22 and relays[-1].transport is None
  root = tmp_path / "diag"
  monkeypatch.setattr(diagctl, "generate_device_key", test_remote_diag.fake_keygen)
  assert diagctl.main(["setup", "--import", blob(), "--always-on"], root=root) == 0
  config = load_config(root)
  assert len(config.servers) == 8 and config.servers[0].transport["protocol"] == "vless-reality"

  helpers, commands = [], []

  class FakeHelper:
    def __init__(self, transport_, port, path):
      self.port, self.stopped = port, False
      helpers.append(self)

    def start(self):
      pass

    def stop(self):
      self.stopped = True

  procs = []
  supervisor = transport.TunnelSupervisor(config, root, spawn=lambda c: commands.append(c) or procs.append(FakeProc()) or procs[-1],
                                          helper_factory=FakeHelper)
  supervisor.step(True)
  proxy = next(part for part in commands[0] if part.startswith("ProxyCommand="))
  assert "socks_connect.py 127.0.0.1 10800 %h %p" in proxy and commands[0][-1] == "tunnel@127.0.0.1"
  procs[0].code = 255
  supervisor.step(True)
  assert helpers[0].stopped and supervisor.server.name == "vps-hysteria2"


def test_bad_import_strings_are_refused():
  for value in ("not base64!", base64.b64encode(b"[]").decode(), blob(v=2)):
    with pytest.raises(ConfigError):
      diagctl.relays_from_import(value, 22001)


class FakeBridge:
  def __init__(self, up=True):
    self.up, self.started, self.stopped = up, 0, 0

  def start(self):
    self.started += 1
    if not self.up:
      raise OSError("synthetic: relay unreachable")

  def alive(self):
    return self.up

  def stop(self):
    self.stopped += 1


def egress_config(routes, root):
  payload = config_payload()
  payload["servers"].append({"name": "vps-vless-reality", "host": "127.0.0.1", "port": 22, "user": "tunnel",
                             "remote_port": 22001, "host_key": HOST_KEY, "transport": TRANSPORTS[0]})
  payload["egress"] = {"relay": "vps-vless-reality", "routes": routes}
  (root / "config.json").write_text(json.dumps(payload))
  return load_config(root)


def test_route_modes_apply_git_and_osm_and_revert(tmp_path, root):
  calls = []
  bridge = FakeBridge(up=True)
  config = egress_config({"updates": "auto", "osm": "bridge"}, root)
  manager = egress.EgressManager(config, root, helper_factory=lambda *a: bridge, repo=tmp_path,
                                 git_set=lambda repo, url: calls.append(url))
  assert manager.step() == {"bridge": "up", "routes": {"updates": "bridge", "osm": "bridge"}}
  assert calls == ["socks5h://127.0.0.1:1088"]
  assert "HTTPS_PROXY=socks5://127.0.0.1:1088" in egress.osm_env_path(root).read_text()
  manager.step()
  assert calls == ["socks5h://127.0.0.1:1088"]  # unchanged routes are not re-applied
  bridge.up = False  # bridge dies: auto falls back to direct, explicit bridge stays on the bridge
  status = manager.step()
  assert status == {"bridge": "down", "routes": {"updates": "direct", "osm": "bridge"}} and calls[-1] is None
  manager.stop()
  assert egress.osm_env_path(root).read_text() == "" and calls[-1] is None


def test_bridge_failure_backs_off_and_direct_only_needs_no_bridge(tmp_path, root):
  clock = [0.]
  bridge = FakeBridge(up=False)
  config = egress_config({"updates": "auto"}, root)
  manager = egress.EgressManager(config, root, helper_factory=lambda *a: bridge, repo=tmp_path,
                                 git_set=lambda repo, url: None, clock=lambda: clock[0])
  assert manager.step()["bridge"] == "down" and bridge.started == 1
  manager.step()
  assert bridge.started == 1  # retry only after RETRY_S
  clock[0] += egress.RETRY_S
  manager.step()
  assert bridge.started == 2
  direct = egress.EgressManager(egress_config({"updates": "direct", "osm": "direct"}, root), root,
                                helper_factory=lambda *a: pytest.fail("no bridge needed"), repo=tmp_path,
                                git_set=lambda repo, url: None)
  assert direct.step()["bridge"] == "off"


def test_route_command_and_gate(tmp_path, root):
  egress_config({}, root)
  assert not session.SessionGate(root)()  # no bridge routes, no session -> diagd not needed
  assert diagctl.main(["route", "osm", "bridge"], root=root) == 0
  config = load_config(root)
  assert config.egress.route("osm") == "bridge" and config.egress.route("updates") == "direct"
  assert session.SessionGate(root)()  # bridge route keeps diagd running without a session
  assert diagctl.main(["route", "updates", "auto"], root=root) == 0
  assert load_config(root).egress.route("updates") == "auto"
  payload = json.loads((root / "config.json").read_text())
  payload["egress"]["relay"] = "ru"  # a relay without transport cannot serve the bridge
  with pytest.raises(ConfigError):
    parse_config(payload)
  assert replace(load_config(root).egress, socks_port=1090).socks_port == 1090
  assert EgressConfig("x", ()).route("osm") == "direct"
