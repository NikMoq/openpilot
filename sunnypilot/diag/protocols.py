"""Obfuscating transports that carry the diagnostics SSH connection.

Each transport runs a local helper (Xray-core or Hysteria2) exposing SOCKS5 on
127.0.0.1; SSH reaches the relay's own sshd (127.0.0.1:22 on the server)
through it. Authentication and encryption of the session itself stay SSH, so
a transport only has to get bytes through censorship, DPI and IP blocking:

  vless-reality  TLS 1.3 indistinguishable from a real site (best vs RU/CN DPI)
  vless-xhttp    HTTP request/response stream; works behind a CDN (IP blocking)
  vless-ws       WebSocket; works behind a CDN
  vless-grpc     gRPC/HTTP2; works behind a CDN
  shadowsocks    Shadowsocks-2022 (AEAD, random-looking)
  hysteria2      QUIC with salamander obfuscation; tolerant of lossy links
  vpn-subscription  a commercial VPN subscription (subscription.py): Xray picks the fastest live
                 server; SSH then reaches the relay's public sshd through it

Stdlib only. Our servers only allow 127.0.0.1:22 as destination (no open proxy).
"""
from __future__ import annotations

import os
import platform
import re
from pathlib import Path

PROTOCOLS = ("vless-reality", "vless-xhttp", "vless-ws", "vless-grpc", "shadowsocks", "hysteria2", "vpn-subscription")
SUBSCRIPTION = "vpn-subscription"  # servers come from private/vpn_subscription.json, not from the transport
SS_METHODS = ("2022-blake3-aes-128-gcm", "2022-blake3-aes-256-gcm", "2022-blake3-chacha20-poly1305")
FINGERPRINTS = ("chrome", "firefox", "safari", "edge", "ios", "android", "random", "randomized")
_UUID = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_HOST = re.compile(r"\A(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z")
_IPV4 = re.compile(r"\A(?:\d{1,3}\.){3}\d{1,3}\Z")
_B64URL = re.compile(r"\A[A-Za-z0-9_-]{40,48}=?\Z")
_SHORT_ID = re.compile(r"\A(?:[0-9a-f]{2}){0,8}\Z")
_PATH = re.compile(r"\A/[A-Za-z0-9._~/-]{0,127}\Z")
_SERVICE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
_SECRET = re.compile(r"\A[A-Za-z0-9+/=_.~-]{16,128}\Z")
_PIN = re.compile(r"\A(?:[0-9a-fA-F]{2}:?){31}[0-9a-fA-F]{2}\Z")


class TransportError(ValueError):
  pass


def _host(value, field):
  if not isinstance(value, str) or not (_HOST.match(value) or _IPV4.match(value)):
    raise TransportError(f"{field}: invalid host")
  return value


def _port(value, field):
  if type(value) is not int or not 1 <= value <= 65535:
    raise TransportError(f"{field}: invalid port")
  return value


def _match(pattern, value, field):
  if not isinstance(value, str) or not pattern.match(value):
    raise TransportError(f"{field}: invalid value")
  return value


def validate_transport(raw) -> dict:
  """Normalized copy of a transport description, or TransportError."""
  if not isinstance(raw, dict):
    raise TransportError("transport must be an object")
  protocol = raw.get("protocol")
  if protocol not in PROTOCOLS:
    raise TransportError(f"unknown transport protocol {protocol!r}")
  if protocol == SUBSCRIPTION:
    return {"protocol": protocol}
  out = {"protocol": protocol, "address": _host(raw.get("address"), "address"), "port": _port(raw.get("port"), "port")}
  if protocol.startswith("vless-"):
    out["uuid"] = _match(_UUID, raw.get("uuid"), "uuid")
  fingerprint = raw.get("fingerprint", "chrome")
  if fingerprint not in FINGERPRINTS:
    raise TransportError("fingerprint: unsupported")
  if protocol == "vless-reality":
    out.update(sni=_host(raw.get("sni"), "sni"), public_key=_match(_B64URL, raw.get("public_key"), "public_key"),
               short_id=_match(_SHORT_ID, raw.get("short_id", ""), "short_id"), fingerprint=fingerprint)
  elif protocol in ("vless-xhttp", "vless-ws", "vless-grpc"):
    tls = raw.get("tls", False)
    if type(tls) is not bool:
      raise TransportError("tls must be true or false")
    out["tls"] = tls
    host = raw.get("host")
    out["host"] = _host(host, "host") if host is not None else None
    sni = raw.get("sni")
    out["sni"] = _host(sni, "sni") if sni is not None else (out["host"] if tls else None)
    if tls and out["sni"] is None:
      raise TransportError("sni required with tls")
    out["fingerprint"] = fingerprint
    if protocol == "vless-grpc":
      out["service"] = _match(_SERVICE, raw.get("service"), "service")
    else:
      out["path"] = _match(_PATH, raw.get("path"), "path")
  elif protocol == "shadowsocks":
    method = raw.get("method")
    if method not in SS_METHODS:
      raise TransportError("shadowsocks method must be a 2022 AEAD method")
    out.update(method=method, password=_match(_SECRET, raw.get("password"), "password"))
  elif protocol == "hysteria2":
    out.update(auth=_match(_SECRET, raw.get("auth"), "auth"), obfs=_match(_SECRET, raw.get("obfs"), "obfs"),
               sni=_host(raw.get("sni"), "sni"), pin_sha256=_match(_PIN, raw.get("pin_sha256"), "pin_sha256").replace(":", "").lower())
  return out


def helper_binary_name(transport: dict) -> str:
  return "hysteria" if transport["protocol"] == "hysteria2" else "xray"


def bin_dir() -> Path:
  override = os.environ.get("DIAG_BIN_DIR")
  if override:
    return Path(override)
  machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
  return Path(__file__).resolve().parents[2] / "third_party" / "diag_transports" / machine


def _stream(transport: dict) -> dict:
  protocol = transport["protocol"]
  if protocol == "vless-reality":
    return {"network": "tcp", "security": "reality",
            "realitySettings": {"serverName": transport["sni"], "fingerprint": transport["fingerprint"],
                                "publicKey": transport["public_key"], "shortId": transport["short_id"]}}
  if protocol == "shadowsocks":
    return {"network": "tcp"}
  stream = {"security": "tls" if transport["tls"] else "none"}
  if transport["tls"]:
    stream["tlsSettings"] = {"serverName": transport["sni"], "fingerprint": transport["fingerprint"], "alpn": ["h2", "http/1.1"]}
  if protocol == "vless-xhttp":
    stream.update(network="xhttp", xhttpSettings={"path": transport["path"], "mode": "auto",
                                                  **({"host": transport["host"]} if transport["host"] else {})})
  elif protocol == "vless-ws":
    stream.update(network="ws", wsSettings={"path": transport["path"], **({"host": transport["host"]} if transport["host"] else {})})
  else:
    stream.update(network="grpc", grpcSettings={"serviceName": transport["service"]})
  return stream


def xray_client_config(transport: dict, socks_port: int) -> dict:
  protocol = transport["protocol"]
  if protocol == "shadowsocks":
    outbound = {"protocol": "shadowsocks", "settings": {"servers": [{
      "address": transport["address"], "port": transport["port"], "method": transport["method"], "password": transport["password"]}]}}
  else:
    user = {"id": transport["uuid"], "encryption": "none"}
    if protocol == "vless-reality":
      user["flow"] = "xtls-rprx-vision"
    outbound = {"protocol": "vless", "settings": {"vnext": [{"address": transport["address"], "port": transport["port"], "users": [user]}]}}
  outbound.update(tag="relay", streamSettings=_stream(transport))
  return {
    "log": {"loglevel": "warning"},
    "inbounds": [{"tag": "socks", "listen": "127.0.0.1", "port": socks_port, "protocol": "socks",
                  "settings": {"auth": "noauth", "udp": False}}],
    "outbounds": [outbound],
  }


def hysteria_client_config(transport: dict, socks_port: int) -> dict:
  return {
    "server": f"{transport['address']}:{transport['port']}",
    "auth": transport["auth"],
    "obfs": {"type": "salamander", "salamander": {"password": transport["obfs"]}},
    # Self-signed relay certificate: trust is the pinned fingerprint (plus SSH inside).
    "tls": {"sni": transport["sni"], "insecure": True, "pinSHA256": transport["pin_sha256"]},
    "socks5": {"listen": f"127.0.0.1:{socks_port}"},
    "lazy": False,
  }


def helper_command(transport: dict, config_path: Path) -> list[str]:
  binary = str(bin_dir() / helper_binary_name(transport))
  if transport["protocol"] == "hysteria2":
    return [binary, "client", "--disable-update-check", "-c", str(config_path)]
  return [binary, "run", "-c", str(config_path)]


def client_config(transport: dict, socks_port: int) -> dict:
  if transport["protocol"] == "hysteria2":
    return hysteria_client_config(transport, socks_port)
  return xray_client_config(transport, socks_port)
