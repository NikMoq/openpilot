#!/usr/bin/env python3
"""SSH ProxyCommand through a local SOCKS5 helper (replaces `nc -X 5`).

  ProxyCommand=python3 socks_connect.py 127.0.0.1 <socks_port> %h %p

Standalone on purpose (stdlib only, no package imports): ssh runs it in a new
process without the manager's module setup. Relays stdin/stdout <-> socket.
"""
from __future__ import annotations

import ipaddress
import os
import select
import socket
import struct
import sys

CONNECT_TIMEOUT_S = 30.


class SocksError(OSError):
  pass


def _recv_exact(sock: socket.socket, count: int) -> bytes:
  data = b""
  while len(data) < count:
    chunk = sock.recv(count - len(data))
    if not chunk:
      raise SocksError("SOCKS proxy closed the connection")
    data += chunk
  return data


def socks5_connect(proxy_host: str, proxy_port: int, host: str, port: int, timeout: float = CONNECT_TIMEOUT_S) -> socket.socket:
  sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
  try:
    sock.sendall(b"\x05\x01\x00")  # version 5, one method: no authentication
    if _recv_exact(sock, 2) != b"\x05\x00":
      raise SocksError("SOCKS proxy refused no-auth method")
    try:
      address = ipaddress.ip_address(host)
      target = (b"\x01" if address.version == 4 else b"\x04") + address.packed
    except ValueError:
      encoded = host.encode("idna")
      if not 0 < len(encoded) < 256:
        raise SocksError("invalid target host") from None
      target = b"\x03" + bytes([len(encoded)]) + encoded
    sock.sendall(b"\x05\x01\x00" + target + struct.pack(">H", port))
    version, reply, _, kind = _recv_exact(sock, 4)
    if version != 5 or reply != 0:
      raise SocksError(f"SOCKS connect failed (reply {reply})")
    _recv_exact(sock, {1: 4, 4: 16}.get(kind, 0) or _recv_exact(sock, 1)[0])
    _recv_exact(sock, 2)
    sock.settimeout(None)
    return sock
  except BaseException:
    sock.close()
    raise


def relay(sock: socket.socket, stdin_fd: int, stdout_fd: int) -> None:
  open_in = True
  while True:
    readers = [sock] + ([stdin_fd] if open_in else [])
    ready, _, _ = select.select(readers, [], [])
    if sock in ready:
      data = sock.recv(65536)
      if not data:
        return
      view = memoryview(data)
      while view:
        view = view[os.write(stdout_fd, view):]
    if open_in and stdin_fd in ready:
      data = os.read(stdin_fd, 65536)
      if data:
        sock.sendall(data)
      else:
        open_in = False
        try:
          sock.shutdown(socket.SHUT_WR)
        except OSError:
          pass


def main(argv=None) -> int:
  argv = sys.argv[1:] if argv is None else argv
  if len(argv) != 4:
    print("usage: socks_connect.py PROXY_HOST PROXY_PORT HOST PORT", file=sys.stderr)
    return 2
  proxy_host, proxy_port, host, port = argv[0], int(argv[1]), argv[2], int(argv[3])
  try:
    sock = socks5_connect(proxy_host, proxy_port, host, port)
  except OSError as error:
    print(f"socks_connect: {error}", file=sys.stderr)
    return 1
  with sock:
    relay(sock, sys.stdin.fileno(), sys.stdout.fileno())
  return 0


if __name__ == "__main__":
  sys.exit(main())
