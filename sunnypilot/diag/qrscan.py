"""Relay settings from a QR code shown to the driver camera (Settings → Developer → «Настроить по QR»).

Runs only while the UI screen asks for it (qr/request.json refreshed by the UI) and the car is
offroad. Decoded settings are never applied on their own: the scanner validates them, shows a
summary (qr/state.json, no secrets) and waits for the owner to press «Применить» (qr/confirm.json
with the matching token). After applying it publishes the `setup_relay.sh add-device` line, which
the UI shows as a QR code for the owner's phone.

Files under the diag root (0700):
  qr/request.json   UI → scanner: screen open (mtime is the heartbeat)
  qr/state.json     scanner → UI: starting / scanning / found / invalid / applied / error
  qr/confirm.json   UI → scanner: {"token": ...} apply the shown settings
  qr/preview.pgm    scanner → UI: small mirrored camera snapshot (0600)
  private/qr_pending.bin  raw QR payload awaiting confirmation (0600)
"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

import numpy as np

from openpilot.sunnypilot.diag import diagctl, qrdecode
from openpilot.sunnypilot.diag.config import ConfigError, atomic_write, diag_root, ensure_dirs, load_config
from openpilot.sunnypilot.diag.qrgate import QrScanGate, confirm_path, pending_path, qr_dir, state_path
from openpilot.sunnypilot.diag.session import audit

FRAME_TIME_BUDGET_S = 2.0  # per frame; the next frame is a fresh chance anyway
DEFAULT_REMOTE_PORT = 22001
PREVIEW_STEP = 4  # 1928x1208 -> 482x302


def preview_path(root: Path) -> Path:
  return qr_dir(root) / "preview.pgm"


def write_preview(root: Path, gray: np.ndarray) -> None:
  """Small mirrored grayscale snapshot for the UI (a plain image instead of a live GL camera view,
  which crashed the UI on Wayland when the dialog closed). No fsync: it is rewritten every frame."""
  small = np.ascontiguousarray(gray[::PREVIEW_STEP, ::PREVIEW_STEP][:, ::-1])
  path = preview_path(root)
  temporary = path.with_name(".preview.tmp")
  with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as stream:
    stream.write(b"P5\n%d %d\n255\n" % (small.shape[1], small.shape[0]) + small.tobytes())
  os.replace(temporary, path)


def gray_from_buf(buf) -> np.ndarray:
  """Y plane of an NV12 VisionBuf as an owned (height, width) array."""
  data = np.asarray(buf.data)
  return np.array(data[:buf.height * buf.stride].reshape(buf.height, buf.stride)[:, :buf.width])


class Scanner:
  def __init__(self, root: Path, *, decode=None, clock=time.time):  # noqa: TID251 -- state timestamps for the UI
    self.root, self._decode, self._clock = root, decode, clock
    self.pending: bytes | None = None
    self.line: str | None = None
    self.url: str | None = None  # VPN subscription found instead of relay settings
    self.token: str | None = None
    self.frames = 0
    self.state: dict = {}
    self.done = False
    ensure_dirs(root)
    qr_dir(root).mkdir(mode=0o700, exist_ok=True)
    for stale in (confirm_path(root), pending_path(root)):
      stale.unlink(missing_ok=True)
    self.write_state("starting")

  def write_state(self, state: str, **fields) -> None:
    self.state = {"state": state, "updated_at": round(self._clock(), 3), "frames": self.frames, **fields}
    atomic_write(state_path(self.root), json.dumps(self.state, ensure_ascii=False).encode())

  def _remote_port(self) -> int:
    try:
      return load_config(self.root).servers[0].remote_port
    except (ConfigError, IndexError):
      return DEFAULT_REMOTE_PORT

  def on_frame(self, gray: np.ndarray) -> None:
    if self.done:
      return
    write_preview(self.root, gray)
    self.frames += 1
    lens = qrdecode.driver_camera_lens(gray.shape[1], gray.shape[0])
    decode = self._decode or qrdecode.decode
    payloads = decode(gray, lenses=(lens, None) if lens else (None,), time_budget=FRAME_TIME_BUDGET_S)
    for payload in payloads:
      self.on_payload(payload)
    if not payloads and self.state.get("state") in ("starting", "scanning"):
      self.write_state("scanning")

  def on_payload(self, payload: bytes) -> None:
    if payload == self.pending:
      return
    try:
      url = diagctl.subscription_from_qr(payload)  # second kind of code: a VPN subscription link
      if url is not None:
        line, summary = None, diagctl.subscription_summary(self.root, url)
      else:
        line = diagctl.export_line_from_qr(payload)
        summary = diagctl.import_summary(line, self._remote_port())
    except ConfigError as error:
      if self.pending is None:  # keep showing an already found valid code
        self.write_state("invalid", message=str(error)[:120])
      return
    self.pending, self.line, self.url, self.token = payload, line, url, secrets.token_hex(8)
    atomic_write(pending_path(self.root), payload)
    audit("qr_scanned", root=self.root, relay=summary["name"], routes=summary["routes"], kind="vpn" if url else "relay")
    self.write_state("found", token=self.token, summary=summary)

  def _apply_subscription(self) -> None:
    try:
      config = diagctl.apply_subscription(self.root, self.url)
      # Same relays (egress kept); only switches the channel to always-on as the screen promised.
      _, public = diagctl.apply_servers(self.root, config.servers, add=True, always_on=True, source="qr") if config else (None, None)
      if public is None:
        public = diagctl.generate_device_key(self.root).with_suffix(".pub").read_text().strip()
    except (ConfigError, OSError, ValueError) as error:
      self.write_state("error", message=str(error)[:120])
      return
    pending_path(self.root).unlink(missing_ok=True)
    self.done = True
    routes = len(config.servers) if config else 0
    audit("qr_applied", root=self.root, relay="vpn-subscription", routes=routes)
    self.write_state("applied", routes=routes, device_key=public,
                     add_device=diagctl.add_device_command(public, self._remote_port()))

  def check_confirm(self) -> None:
    path = confirm_path(self.root)
    try:
      if path.stat().st_size > 1024:
        raise ValueError
      request = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
      return
    except (OSError, ValueError):
      path.unlink(missing_ok=True)
      return
    path.unlink(missing_ok=True)
    if self.done or (self.line is None and self.url is None) or not isinstance(request, dict) or request.get("token") != self.token:
      return
    if self.url is not None:
      self._apply_subscription()
      return
    port = self._remote_port()
    try:
      servers = tuple(diagctl.relays_from_import(self.line, port))
      config, public = diagctl.apply_servers(self.root, servers, add=True, always_on=True, source="qr")
    except (ConfigError, OSError) as error:
      self.write_state("error", message=str(error)[:120])
      return
    pending_path(self.root).unlink(missing_ok=True)
    self.done = True
    audit("qr_applied", root=self.root, relay=servers[0].name, routes=len(config.servers))
    self.write_state("applied", routes=len(config.servers), device_key=public,
                     add_device=diagctl.add_device_command(public, port))


def run(root: Path | None = None, *, client_factory=None, gate=None, sleep=time.sleep) -> None:
  root = root or diag_root()
  gate = gate or QrScanGate(root)
  scanner = Scanner(root)
  if client_factory is None:
    from msgq.visionipc import VisionIpcClient, VisionStreamType

    def client_factory():
      return VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_DRIVER, True)
  client = client_factory()
  try:
    while gate():
      scanner.check_confirm()
      if scanner.done:
        sleep(0.5)
        continue
      if not client.is_connected():
        client.connect(False)
        sleep(0.2)
        continue
      buf = client.recv(200)
      if buf is None:
        continue
      scanner.on_frame(gray_from_buf(buf))
      sleep(0.05)
  finally:
    pending_path(root).unlink(missing_ok=True)
    preview_path(root).unlink(missing_ok=True)
    if not scanner.done:
      scanner.write_state("stopped")


def main() -> None:
  os.nice(5)  # background helper; offroad only
  run()


if __name__ == "__main__":
  main()
