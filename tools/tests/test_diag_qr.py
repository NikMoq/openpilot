"""Relay setup by QR code: compact format, numpy QR reader, driver-camera scanner, VPS encoder copy."""
import base64
import copy
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from test_remote_diag import HOST_KEY, fake_keygen
from openpilot.sunnypilot.diag import diagctl, qrdecode, qrformat, qrgate, qrscan
from openpilot.sunnypilot.diag.config import ConfigError, load_config

sys.path.insert(0, str(Path(__file__).resolve().parent))
from diag_qr_synth import qr_matrix, render

ROOT = Path(__file__).resolve().parents[2]
UUID = "206e8d94-a1fb-4044-8c6a-f5072da06e08"
PBK = "z32ePLzGEkxHza4XJfWu_wZbRbMEsXLS_gsAWNeAQSM"
ED25519 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


def export(address="203.0.113.7", cdn=None, xray=True, hysteria=True, **header):
  """Same shape as setup_relay.sh cmd_export."""
  transports = []
  if xray:
    transports += [
      {"protocol": "vless-reality", "address": address, "port": 443, "uuid": UUID, "sni": "www.microsoft.com", "public_key": PBK,
       "short_id": "a1b2c3d4e5f60718"},
      {"protocol": "vless-xhttp", "address": address, "port": 8080, "uuid": UUID, "path": "/5f1e2d3c4b5a", "tls": False},
      {"protocol": "vless-grpc", "address": address, "port": 8082, "uuid": UUID, "service": "g0a1b2c3d4e", "tls": False},
      {"protocol": "vless-ws", "address": address, "port": 8081, "uuid": UUID, "path": "/a0b1c2d3e4f5", "tls": False},
      {"protocol": "shadowsocks", "address": address, "port": 8388, "method": "2022-blake3-aes-128-gcm",
       "password": "c2VjcmV0c2VjcmV0c2VjcmV0"},
    ]
    if cdn:
      transports += [
        {"protocol": "vless-xhttp", "cdn": True, "address": cdn, "port": 443, "uuid": UUID, "path": "/5f1e2d3c4b5a", "tls": True, "host": cdn},
        {"protocol": "vless-grpc", "cdn": True, "address": cdn, "port": 443, "uuid": UUID, "service": "g0a1b2c3d4e", "tls": True, "host": cdn},
        {"protocol": "vless-ws", "cdn": True, "address": cdn, "port": 443, "uuid": UUID, "path": "/a0b1c2d3e4f5", "tls": True, "host": cdn},
      ]
  if hysteria:
    transports.append({"protocol": "hysteria2", "address": address, "port": 443, "auth": "ab" * 24, "obfs": "cd" * 24,
                       "sni": "update.microsoft.com", "pin_sha256": "1a8b16d39a8d53f7f8d95703b490c4d470b32c56e1db1e5a5353b57b71fc37bf"})
  data = {"v": 1, "name": "vps1", "address": address, "user": "tunnel", "ssh_port": 22, "host_key": ED25519, "transports": transports}
  data.update(header)
  return data


def line(data):
  return base64.b64encode(json.dumps(data).encode()).decode()


# --- compact format ---------------------------------------------------------------

@pytest.mark.parametrize("data", [
  export(), export(cdn="cdn.example.com"), export(xray=False), export(hysteria=False), export(address="relay.example.org"),
  export(user="diag", ssh_port=443, name="ru-msk"), export(host_key="ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAI" + "A" * 40)])
def test_compact_round_trip_is_exact_and_small(data):
  packed = qrformat.encode(data)
  assert qrformat.decode(packed) == data
  if data["host_key"].startswith("ssh-ed25519"):  # what setup_relay.sh exports
    assert len(packed) <= 330  # QR version <= 13 at ECC level M
  assert len(packed) * 4 < len(line(data))


def test_full_export_with_cdn_fits_the_device_config(tmp_path, monkeypatch):
  monkeypatch.setattr(diagctl, "generate_device_key", fake_keygen)
  root = tmp_path / "diag"
  assert diagctl.main(["setup", "--import", line(export(cdn="cdn.example.com")), "--always-on"], root=root) == 0
  assert len(load_config(root).servers) == 10
  assert diagctl.main(["setup", "--add", "--import", line(export(cdn="cdn2.example.com", name="vps2", address="198.51.100.9"))],
                      root=root) == 0
  assert len(load_config(root).servers) == 20


def test_compact_form_imports_exactly_like_the_text_line():
  for data in (export(), export(cdn="cdn.example.com")):
    via_qr = diagctl.export_line_from_qr(qrformat.encode(data))
    assert diagctl.relays_from_import(via_qr, 22001) == diagctl.relays_from_import(line(data), 22001)


def test_text_line_in_a_qr_is_accepted_too():
  assert diagctl.export_line_from_qr(line(export()).encode()) == line(export())


@pytest.mark.parametrize("mutate", [
  lambda d: d["transports"][1].update(port="8080"),
  lambda d: d["transports"][2].update(uuid="00000000-0000-0000-0000-000000000000"),
  lambda d: d.update(extra=1),
  lambda d: d["transports"][0].update(fingerprint="firefox"),
  lambda d: d["transports"].pop(1),
])
def test_encoder_refuses_what_it_cannot_reproduce(mutate):
  data = copy.deepcopy(export())
  mutate(data)
  with pytest.raises(qrformat.FormatError):
    qrformat.encode(data)


def test_decoder_rejects_corruption():
  packed = bytearray(qrformat.encode(export()))
  for broken in (bytes(packed[:-1]), b"XX" + bytes(packed[2:]), bytes(packed[:20])):
    with pytest.raises(qrformat.FormatError):
      qrformat.decode(broken)
  packed[10] ^= 1
  with pytest.raises(qrformat.FormatError, match="checksum"):
    qrformat.decode(bytes(packed))
  with pytest.raises(ConfigError):
    diagctl.export_line_from_qr(b"https://example.com/not-a-relay")


def test_setup_relay_embeds_the_same_encoder():
  assert subprocess.run([sys.executable, str(ROOT / "tools/remote_diag/sync_qrformat.py"), "--check"]).returncode == 0
  script = (ROOT / "tools/remote_diag/setup_relay.sh").read_text()
  assert "export --qr" in script and "qrencode -8 -l M" in script


# --- QR reader -----------------------------------------------------------------------

def test_reed_solomon_corrects_up_to_capacity():
  rng = random.Random(7)
  data = [rng.randrange(256) for _ in range(40)]
  # encode with the generator from QrCode.cc: remainder of data * x^n by the generator polynomial
  nsym = 16
  gen = [1]
  for i in range(nsym):
    gen = qrdecode._poly_mul(gen, [1, qrdecode._pow(2, i)])
  _, rem = qrdecode._poly_div(data + [0] * nsym, gen)
  word = data + rem
  for errors in (0, 1, 5, 8):
    damaged = list(word)
    for pos in rng.sample(range(len(word)), errors):
      damaged[pos] ^= rng.randrange(1, 256)
    assert qrdecode.rs_correct(damaged, nsym) == word
  damaged = list(word)
  for pos in rng.sample(range(len(word)), 12):
    damaged[pos] ^= rng.randrange(1, 256)
  with pytest.raises(qrdecode.QRError):
    assert qrdecode.rs_correct(damaged, nsym) == word


@pytest.mark.parametrize("version,level", [(1, "L"), (2, "M"), (5, "Q"), (7, "H"), (10, "M"), (13, "M"), (20, "L"), (27, "Q"), (40, "L")])
def test_grid_decoding_matches_reference_encoder(version, level):
  rng = np.random.default_rng(version)
  capacity = {1: 10, 2: 20, 5: 40, 7: 40, 10: 150, 13: 290, 20: 500, 27: 600, 40: 2000}[version]
  payload = bytes([1]) + rng.integers(0, 256, capacity - 1, dtype=np.uint8).tobytes()
  matrix = qr_matrix(payload, level, version=version)
  assert matrix.shape[0] == version * 4 + 17
  assert qrdecode.decode_grid(matrix) == payload


def test_grid_with_damaged_modules_still_decodes():
  payload = qrformat.encode(export())
  matrix = qr_matrix(payload, "M").copy()
  rng = np.random.default_rng(3)
  fn = qrdecode.function_mask((matrix.shape[0] - 17) // 4)
  ys, xs = np.nonzero(~fn)
  for i in rng.choice(len(ys), 60, replace=False):
    matrix[ys[i], xs[i]] ^= True
  assert qrdecode.decode_grid(matrix) == payload


LENS = qrdecode.driver_camera_lens(1928, 1208)
FRAME_CASES = {
  "centered": {},
  "small_modules": {"module_px": 3.0},
  "large": {"module_px": 6.0},
  "off_center": {"center": (700, 420)},
  "far_corner": {"center": (1250, 800), "module_px": 5.0},
  "rotated_tilted": {"module_px": 5.0, "rotate_deg": 30, "tilt": 0.2},
  "upside_down": {"rotate_deg": 180, "module_px": 5.0},
  "mirrored": {"mirror": True},
  "blurred": {"blur": 1.5},
  "noisy": {"noise": 14},
  "low_contrast": {"dark": 90, "light": 160},
  "glare": {"glare": 60},
  "lens_model_off": {"distortion": 0.1},
}


@pytest.mark.parametrize("case", sorted(FRAME_CASES))
def test_driver_camera_frames_decode(case):
  payload = qrformat.encode(export(cdn="cdn.example.com"))
  frame = render(qr_matrix(payload, "M"), seed=len(case), **FRAME_CASES[case])
  assert qrdecode.decode(frame, lenses=(LENS, None), time_budget=20) == [payload]


def test_empty_frames_and_time_budget():
  rng = np.random.default_rng(0)
  noise = rng.integers(0, 255, (1208, 1928), dtype=np.uint8)
  start = time.monotonic()
  assert qrdecode.decode(noise, lenses=(LENS, None), time_budget=1.0) == []
  assert time.monotonic() - start < 6
  assert qrdecode.decode(np.full((1208, 1928), 128, np.uint8)) == []
  assert qrdecode.decode(np.zeros((10, 10), np.uint8)) == []


def test_lens_model_round_trip():
  pts = np.array([[964.0, 604.0], [500.0, 300.0], [1400.0, 900.0], [1000.0, 700.0]])  # within ~70 deg of the axis
  assert np.allclose(LENS.to_frame(LENS.to_ideal(pts)), pts, atol=1e-6)
  assert qrdecode.driver_camera_lens(640, 480) is None


# --- scanner ---------------------------------------------------------------------------

@pytest.fixture
def scan_root(tmp_path, monkeypatch):
  monkeypatch.setattr(diagctl, "generate_device_key", fake_keygen)
  root = tmp_path / "diag"
  root.mkdir()
  return root


def fake_decoder(payloads):
  calls = []

  def decode(gray, lenses, time_budget):
    calls.append((gray.shape, lenses, time_budget))
    return payloads.pop(0) if payloads else []
  return decode, calls


def test_gate_follows_the_ui_request(tmp_path):
  root = tmp_path / "diag"
  now = [1_800_000_000.0]
  gate = qrgate.QrScanGate(root, clock=lambda: now[0])
  assert not gate(False)
  qrgate.request_path(root).parent.mkdir(parents=True)
  qrgate.request_path(root).write_text("{}")
  os.utime(qrgate.request_path(root), (now[0], now[0]))
  assert gate(False) and not gate(True)  # never while driving
  now[0] += qrgate.REQUEST_TTL_S + 1
  assert not gate(False)  # UI closed or crashed: heartbeat stopped


def test_scanner_shows_summary_and_applies_only_after_confirmation(scan_root):
  payload = qrformat.encode(export(cdn="cdn.example.com"))
  decode, calls = fake_decoder([[], [], [b"garbage"], [payload], [payload]])  # frame 1: half + full; then half finds
  scanner = qrscan.Scanner(scan_root, decode=decode, clock=lambda: 1_800_000_000.0)
  frame = np.zeros((1208, 1928), np.uint8)
  scanner.on_frame(frame)
  assert json.loads(qrgate.state_path(scan_root).read_text())["state"] == "scanning"
  assert calls[0][0] == (604, 964) and calls[0][1][0] is not None and calls[0][2] == qrscan.HALF_TIME_BUDGET_S  # fast half-res try
  assert calls[1][0] == (1208, 1928) and calls[1][1][0] is not None and calls[1][2] == qrscan.FRAME_TIME_BUDGET_S  # then full res
  scanner.on_frame(frame)
  assert json.loads(qrgate.state_path(scan_root).read_text())["state"] == "invalid"
  scanner.on_frame(frame)
  state = json.loads(qrgate.state_path(scan_root).read_text())
  assert state["state"] == "found" and state["summary"]["routes"] == 10 and "vless-ws-cdn" in state["summary"]["transports"]
  text = qrgate.state_path(scan_root).read_text()
  assert PBK not in text and "c2VjcmV0" not in text and UUID not in text  # no secrets in the UI file
  assert qrgate.pending_path(scan_root).read_bytes() == payload
  assert not (scan_root / "config.json").exists()  # nothing applied yet
  scanner.on_frame(frame)  # same code again: same token
  assert json.loads(qrgate.state_path(scan_root).read_text())["token"] == state["token"]

  qrgate.confirm_path(scan_root).write_text(json.dumps({"token": "wrong"}))
  scanner.check_confirm()
  assert not (scan_root / "config.json").exists() and not qrgate.confirm_path(scan_root).exists()

  qrgate.confirm_path(scan_root).write_text(json.dumps({"token": state["token"]}))
  scanner.check_confirm()
  applied = json.loads(qrgate.state_path(scan_root).read_text())
  config = load_config(scan_root)
  assert applied["state"] == "applied" and config.always_on and len(config.servers) == 10
  device_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDevicePublicKeyForTestsOnly000000 comma-diag-mrone"
  port = diagctl.auto_remote_port(device_key)           # a new device takes its own port from its key
  assert port != 22001 and all(s.remote_port == port for s in config.servers)
  assert applied["add_device"] == f'sudo bash setup_relay.sh add-device "{device_key}" {port}'
  assert not qrgate.pending_path(scan_root).exists()
  audit = (scan_root / "audit.jsonl").read_text()
  assert '"qr_scanned"' in audit and '"qr_applied"' in audit and '"source":"qr"' in audit
  scanner.on_frame(frame)  # done: no more decoding
  assert len(calls) == 5


def test_qr_import_adds_to_an_existing_setup(scan_root):
  assert diagctl.main(["setup", "--name", "home", "--host", "diag.example.ru", "--host-key", HOST_KEY, "--remote-port", "22005"],
                      root=scan_root) == 0
  scanner = qrscan.Scanner(scan_root, decode=fake_decoder([[qrformat.encode(export(hysteria=False))]])[0])
  scanner.on_frame(np.zeros((1208, 1928), np.uint8))
  token = json.loads(qrgate.state_path(scan_root).read_text())["token"]
  qrgate.confirm_path(scan_root).write_text(json.dumps({"token": token}))
  scanner.check_confirm()
  config = load_config(scan_root)
  assert config.servers[0].name == "home" and len(config.servers) == 1 + 6
  assert {s.remote_port for s in config.servers} == {22005}
  assert json.loads(qrgate.state_path(scan_root).read_text())["add_device"].endswith(" 22005")


def test_run_loop_reads_frames_until_the_screen_closes(scan_root):
  payload = qrformat.encode(export())

  class Buf:
    width, height, stride = 1928, 1208, 2048
    data = np.zeros(2048 * 1208 * 3 // 2, np.uint8)

  class Client:
    def __init__(self):
      self.connected = False

    def is_connected(self):
      return self.connected

    def connect(self, blocking):
      self.connected = True

    def recv(self, timeout):
      return Buf()

  open_frames = [3]

  def gate():
    open_frames[0] -= 1
    return open_frames[0] >= 0

  decoded = []
  original = qrscan.qrdecode.decode
  try:
    qrscan.qrdecode.decode = lambda gray, **kw: decoded.append(gray.shape) or [payload]
    qrscan.run(scan_root, client_factory=Client, gate=gate, sleep=lambda s: None, background=False)
  finally:
    qrscan.qrdecode.decode = original
  assert decoded == [(604, 964)] * 2  # the half-resolution try already found it
  assert json.loads(qrgate.state_path(scan_root).read_text())["state"] == "stopped"
  assert not qrgate.pending_path(scan_root).exists() and not qrscan.preview_path(scan_root).exists()


def test_preview_is_a_small_mirrored_pgm(scan_root):
  frame = np.zeros((1208, 1928), np.uint8)
  frame[:, :4] = 255  # left edge of the camera image
  qrscan.write_preview(scan_root, frame)
  data = qrscan.preview_path(scan_root).read_bytes()
  header = b"P5\n482 302\n255\n"
  assert data.startswith(header) and len(data) == len(header) + 482 * 302
  image = np.frombuffer(data[len(header):], np.uint8).reshape(302, 482)
  assert image[0, -1] == 255 and image[0, 0] == 0  # mirrored like a mirror
  assert oct(qrscan.preview_path(scan_root).stat().st_mode & 0o777) == "0o600" or os.name != "posix"


def test_background_decoding_keeps_the_preview_moving(scan_root):
  import threading
  payload = qrformat.encode(export())
  release, calls = threading.Event(), []

  def slow_decode(gray, **kw):
    calls.append(1)
    release.wait(5)  # a frame that takes long to decode
    return [payload]

  class Buf:
    width, height, stride = 1928, 1208, 2048
    data = np.zeros(2048 * 1208 * 3 // 2, np.uint8)

  class Client:
    def is_connected(self):
      return True

    def recv(self, timeout):
      return Buf()

  clock, previews = [0.0], []
  original_write = qrscan.write_preview
  qrscan.write_preview = lambda root, gray: previews.append(clock[0]) or original_write(root, gray)
  steps = [0]

  def gate():
    steps[0] += 1
    clock[0] += 0.3
    if steps[0] == 6:
      release.set()  # decoding finishes while the preview kept updating
    return steps[0] < 40

  original = qrscan.qrdecode.decode
  try:
    qrscan.qrdecode.decode = slow_decode
    qrscan.run(scan_root, client_factory=Client, gate=gate, sleep=lambda s: time.sleep(0.005), clock=lambda: clock[0])
  finally:
    qrscan.qrdecode.decode = original
    qrscan.write_preview = original_write
  assert len(previews) >= 5 and sum(1 for p in previews if p < 1.8) >= 5  # ~every frame while frame 1 was decoding
  assert calls and qrscan.preview_path(scan_root).exists() is False
  assert '"qr_scanned"' in (scan_root / "audit.jsonl").read_text()


def test_process_config_runs_scanner_and_camera_only_for_the_qr_screen():
  text = (ROOT / "system/manager/process_config.py").read_text()
  assert 'PythonProcess("diag_qrscan", "sunnypilot.diag.qrscan", diag_qr_scan)' in text
  assert 'return driverview(started, params, CP) or diag_qr_scan(started)' in text
  assert 'NativeProcess("camerad", "system/camerad", ["./camerad"], camera_on,' in text
  assert '"selfdrive.modeld.dmonitoringmodeld", driverview,' in text  # no driver monitoring for the QR screen
  ui = (ROOT / "selfdrive/ui/sunnypilot/qt/diag_qr.h").read_text()
  assert "CameraWidget" not in ui and "preview.pgm" in ui  # no live GL view in the dialog (Wayland crash)
  assert "from openpilot.sunnypilot.diag.qrgate import QrScanGate" in text
  gate_source = (ROOT / "sunnypilot/diag/qrgate.py").read_text()
  assert "numpy" not in gate_source and "qrdecode" not in gate_source  # manager import stays light
