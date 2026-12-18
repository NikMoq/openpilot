"""A comma set up by QR takes its own tunnel port from its device key: no hand-picked ports, no clashes.

18.12.2026: the second car asked for 22001 like the first one; the two would have knocked each other off."""
import re
from pathlib import Path

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from test_remote_diag import fake_keygen
from openpilot.sunnypilot.diag import diagctl, qrscan

ROOT = Path(__file__).resolve().parents[2]
KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJl9RpjTajkcYPtYxf3vpLMbnMfcc+IWdgGqwzgjW+et comma-diag-mrone"
KEY_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIByOizSPSyW4u1EALi1A4duJdEBF0c+W2pNhuw7JpoFT comma-diag"


def test_port_comes_from_the_key_and_stays_off_the_hand_set_ports():
  a, b = diagctl.auto_remote_port(KEY_A), diagctl.auto_remote_port(KEY_B)
  for p in (a, b):
    assert diagctl.AUTO_PORT_BASE <= p < diagctl.AUTO_PORT_BASE + diagctl.AUTO_PORT_SPAN
    assert p not in (22001, 22002)
  assert a != b
  assert diagctl.auto_remote_port(KEY_A.replace("comma-diag-mrone", "other comment")) == a   # comment does not count
  assert diagctl.auto_remote_port(KEY_A) == a                                                 # same key, same port


def test_new_device_gets_its_own_port_and_a_configured_one_keeps_its_port(tmp_path, monkeypatch):
  monkeypatch.setattr(diagctl, "generate_device_key", fake_keygen)
  scanner = qrscan.Scanner(tmp_path)
  public = (tmp_path / "private" / "id_ed25519.pub")
  port = scanner._remote_port()
  assert port == diagctl.auto_remote_port(public.read_text())
  assert port != 22001


def test_server_refuses_a_port_held_by_another_key_and_opens_new_ports_to_home_keys():
  src = (ROOT / "tools/remote_diag/setup_relay.sh").read_text(encoding="utf-8")
  body = src[src.index("cmd_add_device() {"):src.index("cmd_add_home() {")]
  assert re.search(r'permitlisten=\\"127\.0\.0\.1:\$port\\"".*grep -vF " \$material"', body, re.S)
  assert 'die "порт $port уже занят' in body
  assert body.index("die \"порт") < body.index("put_key")
  assert "allow_home_port \"$port\"" in body
