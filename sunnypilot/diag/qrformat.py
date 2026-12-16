"""Compact binary form of the `setup_relay.sh export` line, small enough for a QR code.

The v1 export is base64 JSON (~1.6 KB → QR version 34, 153x153 modules): too dense for
the wide-angle driver camera. This packs exactly the same content into ~300 bytes
(QR version ~11-13) and unpacks back to the identical v1 dict, so validation and
setup keep going through diagctl.relays_from_import unchanged.

Layout (all integers big-endian):
  b"CQ" 0x02 | flags | name | address | [user] | host_key | [xray block] | [cdn] | [hysteria block] | crc32
Strings are packed (tag, length, bytes): hex / base64 / base64url text is stored as raw
bytes and re-encoded on the way back, so the round trip is exact. The encoder refuses
anything it cannot reproduce exactly (then the text form must be used).

Stdlib only; tools/remote_diag/setup_relay.sh embeds the same encoder (tested against this one).
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import struct
import zlib

MAGIC = b"CQ\x02"
MAX_BYTES = 1024
SS_METHODS = ("2022-blake3-aes-128-gcm", "2022-blake3-aes-256-gcm", "2022-blake3-chacha20-poly1305")

F_XRAY, F_HYSTERIA, F_CDN, F_USER, F_SSH_PORT = 1, 2, 4, 8, 16
TAG_TEXT, TAG_HEX, TAG_B64, TAG_B64URL, TAG_PREFIX = 0, 1, 2, 3, 0x80

_HEX = re.compile(r"\A(?:[0-9a-f]{2})+\Z")
_B64 = re.compile(r"\A[A-Za-z0-9+/]+={0,2}\Z")
_B64URL = re.compile(r"\A[A-Za-z0-9_-]+\Z")
_IPV4 = re.compile(r"\A(?:\d{1,3}\.){3}\d{1,3}\Z")
_UUID = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


class FormatError(ValueError):
  pass


# --- packing helpers ---------------------------------------------------------

def _raw_form(text: str) -> tuple[int, bytes]:
  """Shortest exact byte form of a token."""
  if _HEX.match(text):
    return TAG_HEX, bytes.fromhex(text)
  if _B64.match(text) and len(text) % 4 == 0:
    raw = base64.b64decode(text)
    if base64.b64encode(raw).decode() == text:
      return TAG_B64, raw
  if _B64URL.match(text):
    try:
      raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
      raw = None
    if raw is not None and base64.urlsafe_b64encode(raw).decode().rstrip("=") == text:
      return TAG_B64URL, raw
  return TAG_TEXT, text.encode()


def pack_str(text: str) -> bytes:
  if not isinstance(text, str):
    raise FormatError("string expected")
  prefix = b""
  tag, raw = _raw_form(text)
  if tag == TAG_TEXT and len(text) > 2 and text[0].isascii() and text[0].isprintable():
    tag2, raw2 = _raw_form(text[1:])
    if tag2 != TAG_TEXT:
      tag, raw, prefix = tag2 | TAG_PREFIX, raw2, text[0].encode()
  if len(raw) > 255:
    raise FormatError("string too long")
  return bytes([tag]) + prefix + bytes([len(raw)]) + raw


def _unpack_str(data: bytes, pos: int) -> tuple[str, int]:
  tag = _byte(data, pos)
  pos += 1
  prefix = ""
  if tag & TAG_PREFIX:
    prefix = chr(_byte(data, pos))
    pos += 1
    tag &= ~TAG_PREFIX
  length = _byte(data, pos)
  raw = data[pos + 1:pos + 1 + length]
  if len(raw) != length:
    raise FormatError("truncated")
  pos += 1 + length
  if tag == TAG_TEXT:
    try:
      body = raw.decode()
    except UnicodeDecodeError:
      raise FormatError("bad text") from None
  elif tag == TAG_HEX:
    body = raw.hex()
  elif tag == TAG_B64:
    body = base64.b64encode(raw).decode()
  elif tag == TAG_B64URL:
    body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
  else:
    raise FormatError("bad string tag")
  return prefix + body, pos


def _byte(data: bytes, pos: int) -> int:
  if pos >= len(data):
    raise FormatError("truncated")
  return data[pos]


def _u16(data: bytes, pos: int) -> tuple[int, int]:
  if pos + 2 > len(data):
    raise FormatError("truncated")
  return struct.unpack_from(">H", data, pos)[0], pos + 2


def _fixed(data: bytes, pos: int, size: int) -> tuple[bytes, int]:
  if pos + size > len(data):
    raise FormatError("truncated")
  return data[pos:pos + size], pos + size


def _pack_address(address: str) -> bytes:
  if _IPV4.match(address) and all(int(part) <= 255 and str(int(part)) == part for part in address.split(".")):
    return b"\x04" + bytes(int(part) for part in address.split("."))
  return b"\x00" + pack_str(address)


def _unpack_address(data: bytes, pos: int) -> tuple[str, int]:
  kind = _byte(data, pos)
  if kind == 4:
    raw, pos = _fixed(data, pos + 1, 4)
    return ".".join(str(b) for b in raw), pos
  if kind == 0:
    return _unpack_str(data, pos + 1)
  raise FormatError("bad address")


def _pack_host_key(key: str) -> bytes:
  parts = key.split(" ")
  if len(parts) == 2 and parts[0] == "ssh-ed25519":
    try:
      blob = base64.b64decode(parts[1], validate=True)
    except (binascii.Error, ValueError):
      blob = b""
    head = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32)
    if len(blob) == 51 and blob.startswith(head) and base64.b64encode(blob).decode() == parts[1]:
      return b"\x01" + blob[-32:]
  return b"\x00" + pack_str(key)


def _unpack_host_key(data: bytes, pos: int) -> tuple[str, int]:
  kind = _byte(data, pos)
  if kind == 1:
    raw, pos = _fixed(data, pos + 1, 32)
    blob = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + raw
    return "ssh-ed25519 " + base64.b64encode(blob).decode(), pos
  if kind == 0:
    return _unpack_str(data, pos + 1)
  raise FormatError("bad host key")


# --- the export template (mirrors setup_relay.sh cmd_export) -----------------

def _xray_entries(address, uuid, x, cdn):
  entries = [
    {"protocol": "vless-reality", "address": address, "port": x["reality_port"], "uuid": uuid, "sni": x["sni"],
     "public_key": x["public_key"], "short_id": x["short_id"]},
    {"protocol": "vless-xhttp", "address": address, "port": x["xhttp_port"], "uuid": uuid, "path": x["xhttp_path"], "tls": False},
    {"protocol": "vless-grpc", "address": address, "port": x["grpc_port"], "uuid": uuid, "service": x["grpc_service"], "tls": False},
    {"protocol": "vless-ws", "address": address, "port": x["ws_port"], "uuid": uuid, "path": x["ws_path"], "tls": False},
    {"protocol": "shadowsocks", "address": address, "port": x["ss_port"], "method": x["ss_method"], "password": x["ss_password"]},
  ]
  if cdn is not None:
    entries += [
      {"protocol": "vless-xhttp", "cdn": True, "address": cdn, "port": 443, "uuid": uuid, "path": x["xhttp_path"], "tls": True, "host": cdn},
      {"protocol": "vless-grpc", "cdn": True, "address": cdn, "port": 443, "uuid": uuid, "service": x["grpc_service"], "tls": True,
       "host": cdn},
      {"protocol": "vless-ws", "cdn": True, "address": cdn, "port": 443, "uuid": uuid, "path": x["ws_path"], "tls": True, "host": cdn},
    ]
  return entries


def _hysteria_entry(address, h):
  return {"protocol": "hysteria2", "address": address, "port": h["port"], "auth": h["auth"], "obfs": h["obfs"], "sni": h["sni"],
          "pin_sha256": h["pin_sha256"]}


def encode(export: dict) -> bytes:
  """v1 export dict → compact bytes; FormatError when not exactly representable."""
  if not isinstance(export, dict) or export.get("v") != 1 or not isinstance(export.get("transports"), list):
    raise FormatError("not a v1 export")
  if set(export) != {"v", "name", "address", "user", "ssh_port", "host_key", "transports"}:
    raise FormatError("unexpected export fields")
  name, address, user, ssh_port, host_key = (export[k] for k in ("name", "address", "user", "ssh_port", "host_key"))
  if not all(isinstance(v, str) for v in (name, address, user, host_key)) or ssh_port not in (22, 443):
    raise FormatError("bad export header")
  transports = export["transports"]
  by_proto = {t.get("protocol"): t for t in transports if isinstance(t, dict) and not t.get("cdn")}
  flags = (F_USER if user != "tunnel" else 0) | (F_SSH_PORT if ssh_port == 443 else 0)
  out = bytearray(MAGIC)
  body = bytearray(pack_str(name) + _pack_address(address))
  if flags & F_USER:
    body += pack_str(user)
  body += _pack_host_key(host_key)
  cdn = None
  if "vless-reality" in by_proto:
    flags |= F_XRAY
    r, xh, gr, ws, ss = (by_proto.get(p) for p in ("vless-reality", "vless-xhttp", "vless-grpc", "vless-ws", "shadowsocks"))
    if None in (xh, gr, ws, ss):
      raise FormatError("incomplete xray transport set")
    uuid = r.get("uuid")
    if not isinstance(uuid, str) or not _UUID.match(uuid) or ss.get("method") not in SS_METHODS:
      raise FormatError("bad uuid or shadowsocks method")
    cdn_entries = [t for t in transports if isinstance(t, dict) and t.get("cdn")]
    if cdn_entries:
      cdn = cdn_entries[0].get("address")
      if not isinstance(cdn, str):
        raise FormatError("bad cdn domain")
      flags |= F_CDN
    x = {"reality_port": r.get("port"), "sni": r.get("sni"), "public_key": r.get("public_key"), "short_id": r.get("short_id"),
         "xhttp_port": xh.get("port"), "xhttp_path": xh.get("path"), "grpc_port": gr.get("port"), "grpc_service": gr.get("service"),
         "ws_port": ws.get("port"), "ws_path": ws.get("path"), "ss_port": ss.get("port"), "ss_method": ss.get("method"),
         "ss_password": ss.get("password")}
    for port in ("reality_port", "xhttp_port", "grpc_port", "ws_port", "ss_port"):
      if type(x[port]) is not int or not 1 <= x[port] <= 65535:
        raise FormatError("bad port")
    body += bytes.fromhex(uuid.replace("-", ""))
    for port in ("reality_port", "xhttp_port", "grpc_port", "ws_port", "ss_port"):
      body += struct.pack(">H", x[port])
    for key in ("sni", "public_key", "short_id", "xhttp_path", "grpc_service", "ws_path", "ss_password"):
      body += pack_str(x[key])
    body += bytes([SS_METHODS.index(x["ss_method"])])
    if cdn is not None:
      body += pack_str(cdn)
  else:
    x = uuid = None
  if "hysteria2" in by_proto:
    flags |= F_HYSTERIA
    hy = by_proto["hysteria2"]
    h = {k: hy.get(k) for k in ("port", "auth", "obfs", "sni", "pin_sha256")}
    if type(h["port"]) is not int or not 1 <= h["port"] <= 65535:
      raise FormatError("bad port")
    body += struct.pack(">H", h["port"])
    for key in ("auth", "obfs", "sni", "pin_sha256"):
      body += pack_str(h[key])
  else:
    h = None
  out += bytes([flags]) + body
  out += struct.pack(">I", zlib.crc32(bytes(out)))
  if len(out) > MAX_BYTES:
    raise FormatError("export too large for a QR code")
  # Exactness: refuse anything the template does not reproduce byte for byte.
  if decode(bytes(out)) != export:
    raise FormatError("export does not match the standard setup_relay.sh layout; use the text line")
  return bytes(out)


def decode(data: bytes) -> dict:
  """Compact bytes → v1 export dict (same shape setup_relay.sh export produces)."""
  if not isinstance(data, (bytes, bytearray)) or not data.startswith(MAGIC) or not 12 <= len(data) <= MAX_BYTES:
    raise FormatError("not a comma diag QR")
  data = bytes(data)
  if struct.unpack(">I", data[-4:])[0] != zlib.crc32(data[:-4]):
    raise FormatError("checksum mismatch")
  data = data[:-4]
  flags = _byte(data, 3)
  pos = 4
  name, pos = _unpack_str(data, pos)
  address, pos = _unpack_address(data, pos)
  user = "tunnel"
  if flags & F_USER:
    user, pos = _unpack_str(data, pos)
  host_key, pos = _unpack_host_key(data, pos)
  transports = []
  if flags & F_XRAY:
    raw, pos = _fixed(data, pos, 16)
    hexed = raw.hex()
    uuid = f"{hexed[:8]}-{hexed[8:12]}-{hexed[12:16]}-{hexed[16:20]}-{hexed[20:]}"
    x = {}
    for port in ("reality_port", "xhttp_port", "grpc_port", "ws_port", "ss_port"):
      x[port], pos = _u16(data, pos)
    for key in ("sni", "public_key", "short_id", "xhttp_path", "grpc_service", "ws_path", "ss_password"):
      x[key], pos = _unpack_str(data, pos)
    method = _byte(data, pos)
    pos += 1
    if method >= len(SS_METHODS):
      raise FormatError("bad shadowsocks method")
    x["ss_method"] = SS_METHODS[method]
    cdn = None
    if flags & F_CDN:
      cdn, pos = _unpack_str(data, pos)
    transports += _xray_entries(address, uuid, x, cdn)
  if flags & F_HYSTERIA:
    h = {}
    h["port"], pos = _u16(data, pos)
    for key in ("auth", "obfs", "sni", "pin_sha256"):
      h[key], pos = _unpack_str(data, pos)
    transports.append(_hysteria_entry(address, h))
  if pos != len(data):
    raise FormatError("trailing bytes")
  return {"v": 1, "name": name, "address": address, "user": user, "ssh_port": 443 if flags & F_SSH_PORT else 22,
          "host_key": host_key, "transports": transports}


def encode_export_line(line: str) -> bytes:
  """`setup_relay.sh export` text line → compact bytes."""
  try:
    return encode(json.loads(base64.b64decode(line.strip(), validate=True)))
  except (ValueError, binascii.Error) as error:
    if isinstance(error, FormatError):
      raise
    raise FormatError("not a valid export line") from None


def decode_to_export_line(data: bytes) -> str:
  """Compact bytes → the equivalent v1 text line (accepted by diagctl setup --import)."""
  return base64.b64encode(json.dumps(decode(data), separators=(",", ":")).encode()).decode()
