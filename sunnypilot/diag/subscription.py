"""VPN subscription as a transport for the diagnostics SSH connection (NekoBox-style auto choice).

A commercial VPN subscription (the URL its apps import, often hundreds of servers) carries the
SSH connection to the owner's relay (home PC or VPS) when operator whitelists block our own relays.
The subscription is untrusted third-party data: links are parsed strictly into Xray outbounds and
only ever carry the SSH session, whose relay host key stays pinned.

Selection costs almost nothing on the device:
  1. ranking (rare: after a fetch and every RANK_EVERY_S while the channel is up): one TCP connect
     to every server, a few at a time; the RANK_KEEP fastest that answered are kept;
  2. the Xray helper (only while the channel is up) probes those few with a real HTTP request
     (Xray observatory, PROBE_URL every PROBE_INTERVAL) and its leastPing balancer sends traffic
     through the fastest live one, switching on its own when that server dies.

Files (private dir, 0600): vpn_subscription.json {url, fetched_at, links, ranked, ranked_at, error}.
Stdlib only.
"""
from __future__ import annotations

import base64
import binascii
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from openpilot.sunnypilot.diag.config import atomic_write
from openpilot.sunnypilot.diag.protocols import bin_dir

PROTOCOL = "vpn-subscription"
STATE_NAME = "vpn_subscription.json"
USER_AGENT = "v2rayN/7.10.0"  # subscription panels answer this agent with the plain base64 link list
MAX_BODY = 1024 * 1024
MAX_LINKS = 1000
MAX_RANKED = 400            # servers TCP-probed per ranking
RANK_KEEP = 8               # servers handed to Xray for real-traffic probing
RANK_WORKERS = 8
RANK_TIMEOUT_S = 2.0
FETCH_TIMEOUT_S = 20.
FETCH_EVERY_S = 12 * 3600
RANK_EVERY_S = 2 * 3600
RETRY_S = 15 * 60
CHECK_EVERY_S = 60.
PROBE_URL = "https://cp.cloudflare.com/generate_204"
PROBE_INTERVAL = "1m"  # each kept server gets a real request every minute; a dead one is skipped at once
TAG_PREFIX = "vpn-"

_UUID = re.compile(r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")
_DOMAIN = re.compile(r"\A(?=.{1,253}\Z)[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?)*\Z")
_B64URL = re.compile(r"\A[A-Za-z0-9_-]{40,48}=?\Z")
_SHORT_ID = re.compile(r"\A(?:[0-9a-fA-F]{2}){0,8}\Z")
_TEXT = re.compile(r"\A[\x21-\x7e]{1,256}\Z")      # printable ASCII, no spaces
_PATH = re.compile(r"\A[\x21-\x7e]{0,256}\Z")
_SECRET = re.compile(r"\A[^\x00-\x1f\x7f]{1,256}\Z")
FINGERPRINTS = ("chrome", "firefox", "safari", "edge", "ios", "android", "random", "randomized", "360", "qq")
NETWORKS = ("tcp", "ws", "grpc", "xhttp", "splithttp", "httpupgrade")
FLOWS = ("", "xtls-rprx-vision")
SS_METHODS = ("aes-128-gcm", "aes-256-gcm", "chacha20-ietf-poly1305", "chacha20-poly1305", "xchacha20-ietf-poly1305",
              "xchacha20-poly1305", "2022-blake3-aes-128-gcm", "2022-blake3-aes-256-gcm", "2022-blake3-chacha20-poly1305")


class SubscriptionError(ValueError):
  pass


# ---------------------------------------------------------------- parsing

def _host(value) -> str:
  if not isinstance(value, str) or not value:
    raise SubscriptionError("host")
  try:
    address = ipaddress.ip_address(value.strip("[]"))
  except ValueError:
    if not _DOMAIN.match(value) or value.lower() in ("localhost",) or value.lower().endswith(".local"):
      raise SubscriptionError("host") from None
    return value
  if not address.is_global:  # placeholder entries ("0.0.0.0 — 30 дней осталось"), LAN, loopback
    raise SubscriptionError("host")
  return str(address)


def _port(value) -> int:
  try:
    port = int(value)
  except (TypeError, ValueError):
    raise SubscriptionError("port") from None
  if not 1 <= port <= 65535:
    raise SubscriptionError("port")
  return port


def _text(value, pattern=_TEXT, default=None):
  if value in (None, ""):
    if default is not None:
      return default
    raise SubscriptionError("missing value")
  if not isinstance(value, str) or not pattern.match(value):
    raise SubscriptionError("bad value")
  return value


def _name(fragment: str) -> str:
  name = urllib.parse.unquote(fragment or "")
  return "".join(ch for ch in name if ch.isprintable())[:64]


def _stream(network: str, security: str, q: dict, address: str) -> dict:
  network = {"splithttp": "xhttp", "": "tcp"}.get(network, network)
  if network not in NETWORKS:
    raise SubscriptionError(f"network {network}")
  stream = {"network": network, "security": security}
  fingerprint = q.get("fp") or "chrome"
  if fingerprint not in FINGERPRINTS:
    fingerprint = "chrome"
  if security == "reality":
    stream["realitySettings"] = {"serverName": _text(q.get("sni")), "fingerprint": fingerprint,
                                 "publicKey": _text(q.get("pbk"), _B64URL),
                                 "shortId": _text(q.get("sid"), _SHORT_ID, ""), "spiderX": _text(q.get("spx"), _PATH, "")}
  elif security == "tls":
    if q.get("pcs") or q.get("pinnedPeerCertificateChainSha256"):
      # A pinned (usually self-signed) certificate: without the pin TLS never verifies -> unusable server.
      raise SubscriptionError("pinned certificate not supported")
    tls = {"serverName": _text(q.get("sni") or q.get("host") or address), "fingerprint": fingerprint}
    alpn = [a for a in (q.get("alpn") or "").split(",") if a in ("h2", "http/1.1", "h3")]
    if alpn:
      tls["alpn"] = alpn
    stream["tlsSettings"] = tls
  elif security != "none":
    raise SubscriptionError(f"security {security}")
  host = _text(q.get("host"), _TEXT, "")
  path = _text(q.get("path"), _PATH, "/") or "/"
  if network == "ws":
    stream["wsSettings"] = {"path": path, **({"host": host} if host else {})}
  elif network == "httpupgrade":
    stream["httpupgradeSettings"] = {"path": path, **({"host": host} if host else {})}
  elif network == "xhttp":
    mode = q.get("mode") if q.get("mode") in ("auto", "packet-up", "stream-up", "stream-one") else "auto"
    stream["xhttpSettings"] = {"path": path, "mode": mode, **({"host": host} if host else {})}
  elif network == "grpc":
    stream["grpcSettings"] = {"serviceName": _text(q.get("serviceName") or q.get("path"), _TEXT, ""),
                              "multiMode": q.get("mode") == "multi"}
  return stream


def _query(parts) -> dict:
  return {k: v[0] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}


def _vless(parts) -> dict:
  q = _query(parts)
  address, port = _host(parts.hostname), _port(parts.port)
  uuid = urllib.parse.unquote(parts.username or "")
  if not _UUID.match(uuid):
    raise SubscriptionError("uuid")
  flow = q.get("flow", "")
  if flow not in FLOWS:
    raise SubscriptionError("flow")
  if q.get("encryption", "none") not in ("none", ""):
    raise SubscriptionError("vless encryption")
  stream = _stream(q.get("type", "tcp"), q.get("security") or "none", q, address)
  if stream["network"] != "tcp" or stream["security"] == "none":
    flow = ""  # Vision only exists on raw TCP with TLS/REALITY
  user = {"id": uuid, "encryption": "none", **({"flow": flow} if flow else {})}
  return {"protocol": "vless", "settings": {"vnext": [{"address": address, "port": port, "users": [user]}]},
          "streamSettings": stream}


def _trojan(parts) -> dict:
  q = _query(parts)
  address, port = _host(parts.hostname), _port(parts.port)
  password = _text(urllib.parse.unquote(parts.username or ""), _SECRET)
  return {"protocol": "trojan", "settings": {"servers": [{"address": address, "port": port, "password": password}]},
          "streamSettings": _stream(q.get("type", "tcp"), q.get("security") or "tls", q, address)}


def _b64(text: str) -> bytes:
  text = text.strip().replace("-", "+").replace("_", "/")
  try:
    return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
  except (binascii.Error, ValueError):
    raise SubscriptionError("base64") from None


def _shadowsocks(line: str) -> dict:
  body = line[len("ss://"):].split("#", 1)[0].split("?", 1)[0].split("/?", 1)[0]
  if "@" not in body:  # legacy: ss://BASE64(method:password@host:port)
    try:
      body = _b64(body).decode()
    except UnicodeDecodeError:
      raise SubscriptionError("ss") from None
  userinfo, _, server = body.rpartition("@")
  if ":" not in userinfo:
    try:
      userinfo = _b64(urllib.parse.unquote(userinfo)).decode()
    except UnicodeDecodeError:
      raise SubscriptionError("ss") from None
  method, _, password = urllib.parse.unquote(userinfo).partition(":")
  if method.lower() not in SS_METHODS:
    raise SubscriptionError("ss method")
  if method.lower().startswith("2022-"):  # Xray refuses to start at all on a malformed 2022 key
    size = 16 if "128" in method else 32
    for key in password.split(":"):  # "server_key:user_key" for multi-user servers
      try:
        if len(base64.b64decode(key, validate=True)) != size:
          raise SubscriptionError("ss 2022 key length")
      except (binascii.Error, ValueError):
        raise SubscriptionError("ss 2022 key") from None
  if "?" in line.split("#", 1)[0] and "plugin=" in line:
    raise SubscriptionError("ss plugin")
  parts = urllib.parse.urlsplit("//" + server)
  return {"protocol": "shadowsocks", "settings": {"servers": [{"address": _host(parts.hostname), "port": _port(parts.port),
                                                               "method": method.lower(), "password": _text(password, _SECRET)}]},
          "streamSettings": {"network": "tcp"}}


def _vmess(line: str) -> dict:
  try:
    data = json.loads(_b64(line[len("vmess://"):].split("#", 1)[0]))
  except ValueError:
    raise SubscriptionError("vmess json") from None
  if not isinstance(data, dict):
    raise SubscriptionError("vmess json")
  if str(data.get("aid", "0")) not in ("0", ""):
    raise SubscriptionError("vmess alterId")  # legacy MD5 auth
  uuid = str(data.get("id", ""))
  if not _UUID.match(uuid):
    raise SubscriptionError("uuid")
  address, port = _host(str(data.get("add", ""))), _port(data.get("port"))
  q = {key: str(data[src]) for key, src in (("sni", "sni"), ("fp", "fp"), ("alpn", "alpn"), ("host", "host"), ("path", "path"))
       if data.get(src) not in (None, "")}
  if data.get("net") == "grpc" and q.get("path"):
    q["serviceName"] = q["path"]
  security = "tls" if data.get("tls") == "tls" else "none"
  return {"protocol": "vmess", "settings": {"vnext": [{"address": address, "port": port,
                                                       "users": [{"id": uuid, "security": "auto"}]}]},
          "streamSettings": _stream(str(data.get("net") or "tcp"), security, q, address), "_name": str(data.get("ps", ""))}


def parse_link(line: str) -> dict:
  """One share link -> {"name", "address", "port", "outbound"} (Xray outbound without tag)."""
  line = line.strip()
  if len(line) > 4096:
    raise SubscriptionError("link too long")
  scheme = line.split("://", 1)[0].lower()
  if scheme in ("vless", "trojan"):
    parts = urllib.parse.urlsplit(line)
    try:
      outbound = _vless(parts) if scheme == "vless" else _trojan(parts)
    except ValueError as error:  # urlsplit port errors
      raise SubscriptionError(str(error)) from None
    name = _name(parts.fragment)
  elif scheme == "ss":
    outbound, name = _shadowsocks(line), _name(line.split("#", 1)[1] if "#" in line else "")
  elif scheme == "vmess":
    outbound = _vmess(line)
    name = _name(outbound.pop("_name"))
  else:
    raise SubscriptionError(f"unsupported scheme {scheme}")
  server = (outbound["settings"].get("vnext") or outbound["settings"].get("servers"))[0]
  return {"name": name, "address": server["address"], "port": server["port"], "outbound": outbound}


def split_links(body: bytes) -> list[str]:
  """Subscription body (base64 link list or plain lines) -> share links."""
  try:
    text = body.decode("utf-8").strip()
  except UnicodeDecodeError:
    raise SubscriptionError("subscription is not text") from None
  if not text or "://" not in text.splitlines()[0]:
    try:
      text = _b64("".join(text.split())).decode("utf-8")
    except (SubscriptionError, UnicodeDecodeError):
      raise SubscriptionError("subscription is neither links nor base64 links") from None
  return [line.strip() for line in text.splitlines() if "://" in line][:MAX_LINKS]


def parse_links(links: list[str]) -> list[dict]:
  nodes, seen = [], set()
  for link in links:
    try:
      node = parse_link(link)
    except SubscriptionError:
      continue  # hysteria2/tuic/info entries etc.: skipped, the rest still work
    key = json.dumps(node["outbound"], sort_keys=True)
    if key not in seen:
      seen.add(key)
      nodes.append(node)
  return nodes


def valid_url(url: str) -> str:
  url = url.strip()
  parts = urllib.parse.urlsplit(url)
  if parts.scheme not in ("https", "http") or not parts.hostname or len(url) > 2048 or any(c in url for c in "\r\n\0 "):
    raise SubscriptionError("subscription URL must be http(s)://...")
  _port(parts.port or (443 if parts.scheme == "https" else 80))
  return url


# ---------------------------------------------------------------- state

def state_path(private: Path) -> Path:
  return private / STATE_NAME


def load_state(private: Path) -> dict:
  try:
    path = state_path(private)
    if path.stat().st_size > 4 * MAX_BODY:
      return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    return state if isinstance(state, dict) else {}
  except (OSError, ValueError):
    return {}


def save_state(private: Path, state: dict) -> None:
  atomic_write(state_path(private), json.dumps(state, separators=(",", ":")).encode())


def set_url(private: Path, url: str) -> dict:
  state = {"url": valid_url(url)}
  save_state(private, state)
  return state


_parsed: dict = {}


def parsed_nodes(links: list) -> list[dict]:
  """parse_links with a one-entry cache: hundreds of links are parsed once per subscription, not every call."""
  key = hash(tuple(link for link in links if isinstance(link, str)))
  if _parsed.get("key") != key:
    _parsed.update(key=key, nodes=parse_links([link for link in links if isinstance(link, str)]))
  return _parsed["nodes"]


def candidates(state: dict) -> list[dict]:
  """Nodes for the Xray helper: the ranked fastest, else the first ones in subscription order."""
  nodes = parsed_nodes(state.get("links", []))
  ranked = [i for i in state.get("ranked", []) if isinstance(i, int) and 0 <= i < len(nodes)]
  chosen = [nodes[i] for i in ranked] if ranked else nodes
  return chosen[:RANK_KEEP]


API_PORT_OFFSET = 1000  # Xray API (balancer info) on 127.0.0.1:<socks port + offset>


def xray_config(nodes: list[dict], socks_port: int) -> dict:
  if not nodes:
    raise OSError("VPN subscription has no usable servers yet")
  outbounds = [{**node["outbound"], "tag": f"{TAG_PREFIX}{i}"} for i, node in enumerate(nodes)]
  return {
    "log": {"loglevel": "warning"},
    # Only to ask which server the balancer picked (`xray api bi`); loopback only.
    "api": {"tag": "api", "services": ["RoutingService"]},
    "inbounds": [{"tag": "socks", "listen": "127.0.0.1", "port": socks_port, "protocol": "socks",
                  "settings": {"auth": "noauth", "udp": False}},
                 {"tag": "api", "listen": "127.0.0.1", "port": socks_port + API_PORT_OFFSET, "protocol": "dokodemo-door",
                  "settings": {"address": "127.0.0.1"}}],
    "outbounds": outbounds,
    # Real traffic test, one server at a time: an HTTPS request through each, every PROBE_INTERVAL.
    "observatory": {"subjectSelector": [TAG_PREFIX], "probeUrl": PROBE_URL, "probeInterval": PROBE_INTERVAL,
                    "enableConcurrency": False},
    "routing": {"balancers": [{"tag": "vpn", "selector": [TAG_PREFIX], "strategy": {"type": "leastPing"},
                               "fallbackTag": f"{TAG_PREFIX}0"}],
                "rules": [{"type": "field", "inboundTag": ["api"], "outboundTag": "api"},
                          {"type": "field", "inboundTag": ["socks"], "balancerTag": "vpn"}]},
  }


def helper_config(private: Path, socks_port: int) -> dict:
  return xray_config(candidates(load_state(private)), socks_port)


_FLAG = re.compile("[\U0001F1E6-\U0001F1FF]{2}")
_CODE = re.compile(r"(?<![A-Za-z])([A-Z]{2})(?![A-Za-z])")


def country_of(name: str) -> str:
  """Two-letter country from a server name: a flag emoji ("🇳🇱 ...") or a standalone code ("NL-2")."""
  flag = _FLAG.search(name or "")
  if flag:
    return "".join(chr(ord(ch) - 0x1F1E6 + ord("A")) for ch in flag.group())
  code = _CODE.search(name or "")
  return code.group(1) if code else ""


def selected_index(output: str) -> int | None:
  """Index of the server under "Selects:" in `xray api bi` output ("    1   vpn-2")."""
  lines = output.splitlines()
  for i, line in enumerate(lines):
    if line.strip().startswith("- Selects:"):
      for row in lines[i + 1:i + 2]:
        match = re.search(rf"{TAG_PREFIX}(\d+)", row)
        return int(match.group(1)) if match else None
  return None


def current_country(private: Path, socks_port: int, *, run=subprocess.run, binary: Path | None = None) -> str:
  """Country of the server the running helper uses right now ("" when unknown)."""
  binary = binary or bin_dir() / "xray"
  if not binary.is_file():
    return ""
  try:
    result = run([str(binary), "api", "bi", f"--server=127.0.0.1:{socks_port + API_PORT_OFFSET}", "-t", "2", "vpn"],
                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, preexec_fn=_background_priority)
  except (OSError, subprocess.SubprocessError):
    return ""
  index = selected_index(result.stdout) if result.returncode == 0 else None
  nodes = candidates(load_state(private))
  return country_of(nodes[index]["name"]) if index is not None and index < len(nodes) else ""


REFRESH_HOURS = (1, 3, 6, 12, 24)


def set_refresh(private: Path, hours: int | None = None, now: bool = False) -> dict:
  """Owner settings from the screen: how often to re-download the subscription, or right now."""
  state = load_state(private)
  if not state.get("url"):
    return state
  if hours in REFRESH_HOURS:
    state["refresh_s"] = hours * 3600
  if now:
    state["fetched_at"] = 0
  save_state(private, state)
  return state


# ---------------------------------------------------------------- fetch and ranking (refresher thread)

def _socks_https(url: str, socks_port: int, timeout: float) -> tuple[int, dict, bytes]:
  from openpilot.sunnypilot.diag.socks_connect import socks5_connect
  parts = urllib.parse.urlsplit(url)
  port = parts.port or (443 if parts.scheme == "https" else 80)
  sock = socks5_connect("127.0.0.1", socks_port, parts.hostname, port, timeout=timeout)
  sock.settimeout(timeout)
  if parts.scheme == "https":
    sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parts.hostname)
  conn = http.client.HTTPConnection(parts.hostname, port, timeout=timeout)
  conn.sock = sock
  try:
    conn.request("GET", parts.path + ("?" + parts.query if parts.query else "") or "/",
                 headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Host": parts.netloc})
    response = conn.getresponse()
    return response.status, dict(response.getheaders()), response.read(MAX_BODY + 1)
  finally:
    conn.close()


def _direct_https(url: str, timeout: float) -> tuple[int, dict, bytes]:
  import urllib.request
  request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
  try:
    with urllib.request.urlopen(request, timeout=timeout) as response:  # follows redirects itself
      return response.status, dict(response.headers), response.read(MAX_BODY + 1)
  except urllib.error.HTTPError as error:
    return error.code, {}, b""


def fetch(url: str, *, socks_port: int | None = None, timeout: float = FETCH_TIMEOUT_S, opener=None) -> list[str]:
  """Download the subscription (directly, or through a running SOCKS helper) -> share links."""
  for _ in range(4):  # the SOCKS path follows up to three redirects by hand
    if opener is not None:
      status, headers, body = opener(url, socks_port)
    elif socks_port is None:
      status, headers, body = _direct_https(url, timeout)
    else:
      status, headers, body = _socks_https(url, socks_port, timeout)
    location = {k.lower(): v for k, v in headers.items()}.get("location")
    if status in (301, 302, 303, 307, 308) and location:
      url = valid_url(urllib.parse.urljoin(url, location))
      continue
    if status != 200:
      raise OSError(f"subscription HTTP {status}")
    if len(body) > MAX_BODY:
      raise OSError("subscription too large")
    links = split_links(body)
    if not parse_links(links):
      raise SubscriptionError("subscription has no supported servers")
    return links
  raise OSError("too many redirects")


def _tcp_ms(address: str, port: int, timeout: float) -> float | None:
  start = time.monotonic()
  try:
    with socket.create_connection((address, port), timeout=timeout):
      return (time.monotonic() - start) * 1000.
  except OSError:
    return None


def rank(nodes: list[dict], *, connect=_tcp_ms, workers: int = RANK_WORKERS, timeout: float = RANK_TIMEOUT_S,
         keep: int = RANK_KEEP) -> list[int]:
  """Indices of the `keep` servers that accepted a TCP connection fastest (cheap first filter)."""
  probe = nodes[:MAX_RANKED]
  with ThreadPoolExecutor(max_workers=workers) as pool:
    times = list(pool.map(lambda n: connect(n["address"], n["port"], timeout), probe))
  alive = sorted((ms, i) for i, ms in enumerate(times) if ms is not None)
  return [i for _, i in alive[:keep]]


def _background_priority() -> None:
  try:
    os.nice(19)
  except OSError:
    pass


def check_with_xray(nodes: list[dict], private: Path, *, binary: Path | None = None, run=subprocess.run) -> list[int]:
  """Indices of nodes the bundled Xray accepts (`xray run -test`): one malformed server must not stop them all.

  One check for the whole set; only if it fails, one per server. Without the binary (PC) all pass.
  """
  binary = binary or bin_dir() / "xray"
  if not nodes or not binary.is_file():
    return list(range(len(nodes)))
  path = private / ".vpn_check.json"

  def accepted(subset) -> bool:
    atomic_write(path, json.dumps(xray_config(subset, 1)).encode())
    try:
      return run([str(binary), "run", "-test", "-c", str(path)], stdin=subprocess.DEVNULL, capture_output=True,
                 timeout=30, preexec_fn=_background_priority).returncode == 0
    except (OSError, subprocess.SubprocessError):
      return False
  try:
    if accepted(nodes):
      return list(range(len(nodes)))
    return [i for i, node in enumerate(nodes) if accepted([node])]
  finally:
    path.unlink(missing_ok=True)


VERIFY_CANDIDATES = 3 * RANK_KEEP  # fastest by TCP that get the real-traffic check
VERIFY_BASE_PORT = 19100
VERIFY_TIMEOUT_S = 8.
VERIFY_WORKERS = 6


def _probe_ms(socks_port: int, timeout: float) -> float | None:
  """One HTTPS request through a local SOCKS port (the same probe Xray's observatory uses)."""
  start = time.monotonic()
  try:
    status, _, _ = _socks_https(PROBE_URL, socks_port, timeout)
  except (OSError, ValueError, http.client.HTTPException):
    return None
  return (time.monotonic() - start) * 1000. if status in (200, 204) else None


def verify_with_xray(nodes: list[dict], private: Path, *, binary: Path | None = None, popen=subprocess.Popen,
                     probe=_probe_ms, ready=None, base_port: int = VERIFY_BASE_PORT, timeout: float = VERIFY_TIMEOUT_S,
                     check=check_with_xray) -> list[int]:
  """Indices of the servers that really carry traffic, fastest first.

  TCP reachability says little (a server with a pinned certificate or a dead backend still accepts TCP), so every
  candidate gets a real HTTPS request through a temporary Xray with one SOCKS port per server. Runs rarely (each
  ranking), in the background, at the lowest CPU priority. Without the binary (PC) all pass in their order.
  """
  binary = binary or bin_dir() / "xray"
  if not nodes or not binary.is_file():
    return list(range(len(nodes)))
  accepted = check(nodes, private, binary=binary)  # drop servers Xray refuses to load at all
  if not accepted:
    return []
  config = {
    "log": {"loglevel": "none"},
    "inbounds": [{"tag": f"in-{i}", "listen": "127.0.0.1", "port": base_port + i, "protocol": "socks",
                  "settings": {"auth": "noauth", "udp": False}} for i in accepted],
    "outbounds": [{**nodes[i]["outbound"], "tag": f"out-{i}"} for i in accepted],
    "routing": {"rules": [{"type": "field", "inboundTag": [f"in-{i}"], "outboundTag": f"out-{i}"} for i in accepted]},
  }
  path = private / ".vpn_verify.json"
  atomic_write(path, json.dumps(config).encode())
  proc = None
  try:
    proc = popen([str(binary), "run", "-c", str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, preexec_fn=_background_priority)
    is_ready = ready or (lambda port: _tcp_ms("127.0.0.1", port, 0.5) is not None)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not is_ready(base_port + accepted[0]):
      time.sleep(0.2)
    with ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as pool:
      times = list(pool.map(lambda i: probe(base_port + i, timeout), accepted))
  finally:
    if proc is not None:
      proc.terminate()
      try:
        proc.wait(timeout=5)
      except subprocess.TimeoutExpired:
        proc.kill()
    path.unlink(missing_ok=True)
  return [i for ms, i in sorted((ms, i) for ms, i in zip(times, accepted, strict=True) if ms is not None)]


class Refresher:
  """Keeps the subscription fresh and ranked in a background thread while the channel needs it.

  step() never blocks diagd: it only starts the worker when something is due. A new candidate
  list takes effect the next time a helper starts; a working tunnel is never cut for it (Xray
  already switches between the kept servers on its own).
  """
  def __init__(self, private: Path, *, socks_port=None, fetcher=fetch, ranker=None, checker=None,
               clock=time.time, thread_factory=None):  # noqa: TID251 -- persisted timestamps
    self.private, self._socks_port = private, socks_port
    self._fetch, self._clock = fetcher, clock
    self._rank = ranker or (lambda nodes: rank(nodes, keep=VERIFY_CANDIDATES))  # spares for servers that do not work
    self._check = checker or verify_with_xray
    self._thread_factory = thread_factory or (lambda target: threading.Thread(target=target, name="vpn-sub", daemon=True))
    self._thread = None
    self._next_try = 0.
    self._next_check = 0.
    self._seen_url = None
    self.last_error = None

  def due(self, state: dict, struggling: bool = False) -> str | None:
    now = self._clock()
    if state.get("url") != self._seen_url:  # a new subscription (QR/CLI): no back-off from the old one
      self._seen_url, self._next_try = state.get("url"), 0.
    if not state.get("url") or now < self._next_try:
      return None
    fetch_every = float(state.get("refresh_s") or FETCH_EVERY_S)  # owner choice on the screen (1..24 h)
    if not state.get("links") or now - float(state.get("fetched_at", 0)) >= fetch_every:
      return "fetch"
    # Failing tunnel: the kept servers may all be dead (e.g. whitelists just switched on) -> re-rank early.
    if now - float(state.get("ranked_at", 0)) >= (RETRY_S if struggling else min(RANK_EVERY_S, fetch_every)):
      return "rank"
    return None

  def poke(self) -> None:
    """Check on the next step, without the back-off (the owner asked for a refresh)."""
    self._next_try = self._next_check = 0.

  def busy(self) -> bool:
    return self._thread is not None and self._thread.is_alive()

  def step(self, active: bool, struggling: bool = False) -> str | None:
    now = self._clock()
    if not active or self.busy() or now < self._next_check:
      return None
    self._next_check = now + CHECK_EVERY_S  # diagd loops every 2 s; the state file is read once a minute
    job = self.due(load_state(self.private), struggling)
    if job is not None:
      self._next_try = self._clock() + RETRY_S
      self._thread = self._thread_factory(lambda: self._safe_work(job))
      self._thread.start()
    return job

  def _safe_work(self, job: str) -> None:
    try:
      self.work(job)
    except Exception as error:  # a worker crash must never take diagd down; retried after RETRY_S
      self.last_error = type(error).__name__

  def work(self, job: str) -> None:
    state = load_state(self.private)
    if job == "fetch":
      socks = self._socks_port() if callable(self._socks_port) else self._socks_port
      try:
        state["links"] = self._fetch(state["url"]) if socks is None else self._fetch_any(state["url"], socks)
        state["fetched_at"], state["error"] = self._clock(), None
        state.pop("ranked", None)
      except (OSError, ValueError) as error:
        state["error"] = type(error).__name__
        if not state.get("links"):
          self._save(state)
          return
    nodes = parse_links(state.get("links", []))
    ranked = self._rank(nodes)
    working = self._check([nodes[i] for i in ranked], self.private)
    if working:
      state["ranked"] = [ranked[j] for j in working][:RANK_KEEP]
      if state.get("error") == "no_working_servers":
        state["error"] = None
    else:  # nothing carried traffic (no internet, whitelists): keep the reachable ones and say so
      state["ranked"], state["error"] = ranked[:RANK_KEEP], "no_working_servers"
    state["ranked_at"] = self._clock()
    self._save(state)

  def _save(self, state: dict) -> None:
    if load_state(self.private).get("url") == state.get("url"):  # else the owner set another subscription meanwhile
      save_state(self.private, state)

  def _fetch_any(self, url: str, socks: int) -> list[str]:
    try:
      return self._fetch(url)
    except (OSError, ValueError):
      return self._fetch(url, socks_port=socks)  # whitelists may block the panel; try through the VPN itself
