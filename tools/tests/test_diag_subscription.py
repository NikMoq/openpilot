"""VPN subscription transport: link parsing, ranking, balanced Xray config, refresher, QR/CLI import (no network)."""
import base64
import json
import os

import numpy as np
import pytest

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from test_remote_diag import HOST_KEY, FakeProc, fake_keygen
from test_remote_diag_transports import blob
from openpilot.sunnypilot.diag import diagctl, diagd, protocols, qrgate, qrscan, subscription, transport
from openpilot.sunnypilot.diag.config import load_config

UUID = "206e8d94-a1fb-4044-8c6a-f5072da06e08"
PBK = "z32ePLzGEkxHza4XJfWu_wZbRbMEsXLS_gsAWNeAQSM"
URL = "https://sub.example.net/api/sub/s3cr3tT0ken"
NOW = 1_800_000_000.0

REALITY = (f"vless://{UUID}@45.86.0.10:443?encryption=none&flow=xtls-rprx-vision&security=reality&sni=ya.ru&fp=chrome" +
           f"&pbk={PBK}&sid=a1b2c3d4&type=tcp#%F0%9F%87%B3%F0%9F%87%B1%20NL%20%D0%BE%D0%B1%D1%85%D0%BE%D0%B4")
WS_TLS = f"vless://{UUID}@cdn.example.org:443?security=tls&sni=cdn.example.org&type=ws&path=%2Fws%3Fed%3D2048&host=cdn.example.org#ws"
GRPC = f"vless://{UUID}@45.86.0.11:443?security=tls&sni=g.example.org&type=grpc&serviceName=grpcsvc&mode=multi#grpc"
XHTTP = f"vless://{UUID}@45.86.0.12:443?security=reality&sni=www.google.com&pbk={PBK}&type=xhttp&path=%2Fx&mode=packet-up#x"
TROJAN = "trojan://p%40ss-word@45.86.0.13:443?security=tls&sni=t.example.org&type=tcp#trojan"
SS_SIP002 = "ss://" + base64.urlsafe_b64encode(b"chacha20-ietf-poly1305:pw123").decode().rstrip("=") + "@45.86.0.14:8388#ss"
SS_PLAIN = "ss://2022-blake3-aes-128-gcm:MDEyMzQ1Njc4OWFiY2RlZg%3D%3D@45.86.0.15:8389#ss22"
SS_LEGACY = "ss://" + base64.b64encode(b"aes-256-gcm:pw@45.86.0.16:8390").decode() + "#legacy"
VMESS = "vmess://" + base64.b64encode(json.dumps({"v": "2", "ps": "vm", "add": "45.86.0.17", "port": "443", "id": UUID, "aid": "0",
                                                  "net": "ws", "host": "v.example.org", "path": "/v", "tls": "tls",
                                                  "sni": "v.example.org"}).encode()).decode()
SKIPPED = [
  "hysteria2://pw@45.86.0.20:443?sni=h.example.org#hy2",                       # needs another helper binary
  f"vless://{UUID}@0.0.0.0:1#%D0%9E%D1%81%D1%82%D0%B0%D0%BB%D0%BE%D1%81%D1%8C%2030%20%D0%B4%D0%BD%D0%B5%D0%B9",  # info entry
  f"vless://{UUID}@192.168.1.10:443?security=none#lan",                         # private address
  "vless://not-a-uuid@45.86.0.21:443?security=none#bad",
  f"vless://{UUID}@45.86.0.22:443?security=reality&sni=ya.ru#no-pbk",
  "vmess://" + base64.b64encode(json.dumps({"add": "45.86.0.23", "port": 443, "id": UUID, "aid": "64"}).encode()).decode(),
  "ss://" + base64.b64encode(b"rc4-md5:pw").decode() + "@45.86.0.24:8388#weak",
  "tuic://x@45.86.0.25:443#tuic",
]
GOOD = [REALITY, WS_TLS, GRPC, XHTTP, TROJAN, SS_SIP002, SS_PLAIN, SS_LEGACY, VMESS]


def body(links, encode=True):
  text = "\n".join(links).encode()
  return base64.b64encode(text) if encode else text


# --- parsing ---------------------------------------------------------------------------------

def test_every_supported_link_becomes_an_xray_outbound():
  nodes = subscription.parse_links(GOOD + SKIPPED)
  assert len(nodes) == len(GOOD)
  by_name = {n["name"]: n for n in nodes}
  reality = nodes[0]
  assert reality["name"] == "🇳🇱 NL обход" and reality["address"] == "45.86.0.10" and reality["port"] == 443
  out = reality["outbound"]
  assert out["settings"]["vnext"][0]["users"][0] == {"id": UUID, "encryption": "none", "flow": "xtls-rprx-vision"}
  assert out["streamSettings"]["realitySettings"] == {"serverName": "ya.ru", "fingerprint": "chrome", "publicKey": PBK,
                                                       "shortId": "a1b2c3d4", "spiderX": ""}
  ws = by_name["ws"]["outbound"]["streamSettings"]
  assert ws["network"] == "ws" and ws["wsSettings"] == {"path": "/ws?ed=2048", "host": "cdn.example.org"}
  assert ws["tlsSettings"]["serverName"] == "cdn.example.org"
  assert by_name["grpc"]["outbound"]["streamSettings"]["grpcSettings"] == {"serviceName": "grpcsvc", "multiMode": True}
  assert by_name["x"]["outbound"]["streamSettings"]["xhttpSettings"] == {"path": "/x", "mode": "packet-up"}
  assert by_name["trojan"]["outbound"]["settings"]["servers"][0]["password"] == "p@ss-word"
  ss = [by_name[n]["outbound"]["settings"]["servers"][0] for n in ("ss", "ss22", "legacy")]
  assert [(s["method"], s["password"], s["port"]) for s in ss] == [
    ("chacha20-ietf-poly1305", "pw123", 8388), ("2022-blake3-aes-128-gcm", "MDEyMzQ1Njc4OWFiY2RlZg==", 8389), ("aes-256-gcm", "pw", 8390)]
  vm = by_name["vm"]["outbound"]
  assert vm["protocol"] == "vmess" and vm["streamSettings"]["wsSettings"]["host"] == "v.example.org"


def test_subscription_body_forms_and_dedupe():
  links = GOOD + SKIPPED
  assert subscription.split_links(body(links)) == links
  assert subscription.split_links(body(links, encode=False)) == links
  urlsafe = base64.urlsafe_b64encode("\n".join(links).encode()).rstrip(b"=")
  assert subscription.split_links(urlsafe) == links
  assert len(subscription.parse_links([REALITY, REALITY.replace("#", "#copy-")])) == 1  # same server, other name
  with pytest.raises(subscription.SubscriptionError):
    subscription.split_links(b"<html>not a subscription</html>")


@pytest.mark.parametrize("url", ["ftp://x.example/sub", "https://", "https://a b.example/x", "javascript:alert(1)"])
def test_bad_subscription_urls(url):
  with pytest.raises(subscription.SubscriptionError):
    subscription.valid_url(url)


# --- ranking and the helper config -------------------------------------------------------------

def test_ranking_keeps_the_fastest_that_answered():
  nodes = [{"address": f"45.86.{i // 250}.{i % 250}", "port": 443} for i in range(300)]
  latency = {f"45.86.{i // 250}.{i % 250}": (None if i % 3 else 300 - i) for i in range(300)}
  seen = []

  def connect(address, port, timeout):
    seen.append(address)
    return latency[address]
  ranked = subscription.rank(nodes, connect=connect)
  assert len(seen) == 300 and len(ranked) == subscription.RANK_KEEP
  assert ranked == sorted((i for i in range(300) if i % 3 == 0), key=lambda i: 300 - i)[:subscription.RANK_KEEP]
  assert subscription.rank(nodes, connect=lambda *a: None) == []


def test_balanced_config_probes_real_traffic_and_picks_least_ping(tmp_path):
  state = {"url": URL, "links": GOOD, "ranked": [3, 0]}
  subscription.save_state(tmp_path, state)
  config = subscription.helper_config(tmp_path, 10800)
  assert [o["tag"] for o in config["outbounds"]] == ["vpn-0", "vpn-1"]
  assert config["outbounds"][0]["streamSettings"]["network"] == "xhttp"  # ranked order, not subscription order
  assert config["observatory"] == {"subjectSelector": ["vpn-"], "probeUrl": subscription.PROBE_URL,
                                   "probeInterval": subscription.PROBE_INTERVAL, "enableConcurrency": False}
  balancer = config["routing"]["balancers"][0]
  assert balancer["strategy"] == {"type": "leastPing"} and balancer["fallbackTag"] == "vpn-0"
  assert config["routing"]["rules"] == [{"type": "field", "inboundTag": ["socks"], "balancerTag": "vpn"}]
  assert config["inbounds"][0]["listen"] == "127.0.0.1" and config["inbounds"][0]["port"] == 10800
  subscription.save_state(tmp_path, {"url": URL, "links": GOOD})  # not ranked yet: first ones in order
  assert len(subscription.helper_config(tmp_path, 1)["outbounds"]) == subscription.RANK_KEEP
  subscription.save_state(tmp_path, {"url": URL})
  with pytest.raises(OSError):
    subscription.helper_config(tmp_path, 1)


def test_helper_runs_the_subscription_at_lowest_priority(tmp_path, monkeypatch):
  private = tmp_path / "private"
  private.mkdir()
  subscription.save_state(private, {"url": URL, "links": GOOD})
  calls = []
  monkeypatch.setattr(transport.os, "setpriority", lambda *a: calls.append(a), raising=False)
  monkeypatch.setattr(transport.os, "PRIO_PROCESS", 0, raising=False)
  proc = FakeProc()
  proc.pid = 4242
  helper = transport.Helper(protocols.validate_transport({"protocol": "vpn-subscription"}), 10800, private / "helper_x.json",
                            spawn=lambda command: proc, ready=lambda port: True, sleep=lambda _s: None)
  helper.start()
  written = json.loads((private / "helper_x.json").read_text())
  assert written["routing"]["balancers"][0]["tag"] == "vpn" and calls == [(0, 4242, transport.HELPER_NICE)]
  empty = tmp_path / "empty"
  empty.mkdir()
  with pytest.raises(OSError):
    transport.Helper({"protocol": "vpn-subscription"}, 1, empty / "h.json", spawn=lambda c: pytest.fail("no spawn")).start()


# --- fetch and refresher -----------------------------------------------------------------------

def test_fetch_follows_redirects_and_rejects_bad_answers():
  answers = [(302, {"Location": "/real"}, b""), (200, {}, body(GOOD))]
  urls = []

  def opener(url, socks):
    urls.append((url, socks))
    return answers.pop(0)
  assert subscription.fetch(URL, socks_port=1088, opener=opener) == GOOD
  assert urls == [(URL, 1088), ("https://sub.example.net/real", 1088)]
  for answer in [(403, {}, b""), (200, {}, b"x" * (subscription.MAX_BODY + 1)), (200, {}, body(SKIPPED))]:
    with pytest.raises((OSError, ValueError)):
      subscription.fetch(URL, opener=lambda url, socks, a=answer: a)


class Clock:
  def __init__(self):
    self.now = NOW

  def __call__(self):
    return self.now


def refresher(private, clock, fetched=None, socks=None, failures=None):
  calls = []

  def fetcher(url, socks_port=None):
    calls.append(("fetch", socks_port))
    if failures and failures.pop(0):
      raise OSError("blocked")
    return fetched if fetched is not None else GOOD

  def ranker(nodes):
    calls.append(("rank", len(nodes)))
    return [1, 0]
  r = subscription.Refresher(private, socks_port=socks, fetcher=fetcher, ranker=ranker, clock=clock,
                             thread_factory=lambda target: type("T", (), {"start": staticmethod(target), "is_alive": lambda s: False})())
  return r, calls


def test_refresher_fetches_ranks_and_backs_off(tmp_path):
  clock = Clock()
  r, calls = refresher(tmp_path, clock)
  assert r.step(True) is None  # no subscription
  subscription.set_url(tmp_path, URL)
  clock.now += subscription.CHECK_EVERY_S
  assert r.step(False) is None and r.step(True) == "fetch"
  state = subscription.load_state(tmp_path)
  assert state["links"] == GOOD and state["ranked"] == [1, 0] and calls == [("fetch", None), ("rank", len(GOOD))]
  clock.now += subscription.CHECK_EVERY_S
  assert r.step(True) is None  # fresh
  clock.now += subscription.RANK_EVERY_S
  assert r.step(True) == "rank" and calls[-1] == ("rank", len(GOOD))
  clock.now += subscription.RETRY_S + 1
  assert r.step(True, struggling=True) == "rank"  # failing tunnel: re-rank well before RANK_EVERY_S
  clock.now += subscription.FETCH_EVERY_S
  assert r.step(True) == "fetch"


def test_refresher_keeps_old_list_when_panel_is_blocked_and_tries_through_vpn(tmp_path):
  clock = Clock()
  subscription.save_state(tmp_path, {"url": URL, "links": GOOD[:2], "fetched_at": NOW - subscription.FETCH_EVERY_S - 1,
                                     "ranked_at": NOW})
  r, calls = refresher(tmp_path, clock, socks=lambda: 10800, failures=[True, True])
  assert r.step(True) == "fetch"
  state = subscription.load_state(tmp_path)
  assert calls[:2] == [("fetch", None), ("fetch", 10800)]  # direct first, then through the VPN itself
  assert state["links"] == GOOD[:2] and state["error"] == "OSError" and state["ranked"] == [1, 0]
  clock.now += subscription.CHECK_EVERY_S
  assert r.step(True) is None  # back-off after a failure
  subscription.set_url(tmp_path, URL.replace("s3cr3t", "new"))  # owner scanned another subscription
  clock.now += subscription.CHECK_EVERY_S
  assert r.step(True) == "fetch"  # no back-off for a new subscription


def test_refresher_worker_crash_is_contained(tmp_path):
  clock = Clock()
  subscription.set_url(tmp_path, URL)
  r, _ = refresher(tmp_path, clock)
  r._rank = lambda nodes: 1 / 0
  r.step(True)
  assert r.last_error == "ZeroDivisionError"


# --- device setup: CLI, QR, diagd ---------------------------------------------------------------

@pytest.fixture
def droot(tmp_path, monkeypatch):
  monkeypatch.setattr(diagctl, "generate_device_key", fake_keygen)
  return tmp_path / "diag"


def test_cli_adds_vpn_route_in_front_of_our_own_and_removes_it(droot):
  assert diagctl.main(["setup", "--import", blob(), "--always-on"], root=droot) == 0
  assert diagctl.main(["vpn", URL], root=droot) == 0
  config = load_config(droot)
  assert config.servers[0].name == "vps-vpn" and config.servers[0].transport == {"protocol": "vpn-subscription"}
  assert (config.servers[0].host, config.servers[0].port, config.servers[0].host_key) == ("203.0.113.7", 22, HOST_KEY)
  assert [s.name for s in config.servers[1:]][-1] == "vps-ssh" and len(config.servers) == 9
  assert diagctl.main(["setup", "--import", blob(), "--add"], root=droot) == 0  # re-import keeps exactly one VPN route
  assert [s.name for s in load_config(droot).servers].count("vps-vpn") == 1
  assert diagctl.main(["vpn", "--off"], root=droot) == 0
  assert all(not s.name.endswith("-vpn") for s in load_config(droot).servers)
  assert not subscription.state_path(droot / "private").exists()


def test_subscription_first_relay_later(droot):
  assert diagctl.main(["vpn", URL], root=droot) == 0
  assert not (droot / "config.json").exists()
  assert diagctl.main(["setup", "--import", blob()], root=droot) == 0
  assert load_config(droot).servers[0].name == "vps-vpn"


def test_qr_with_a_subscription_link_asks_then_applies(droot):
  assert diagctl.main(["setup", "--import", blob()], root=droot) == 0
  payloads = [[URL.encode()]]
  scanner = qrscan.Scanner(droot, decode=lambda gray, lenses, time_budget: payloads.pop(0) if payloads else [])
  scanner.on_frame(np.zeros((1208, 1928), np.uint8))
  state = json.loads(qrgate.state_path(droot).read_text())
  assert state["state"] == "found" and state["summary"]["name"] == "VPN-подписка"
  assert state["summary"]["address"] == "sub.example.net" and "s3cr3t" not in qrgate.state_path(droot).read_text()
  assert not subscription.state_path(droot / "private").exists()  # nothing applied before confirmation
  qrgate.confirm_path(droot).write_text(json.dumps({"token": state["token"]}))
  scanner.check_confirm()
  applied = json.loads(qrgate.state_path(droot).read_text())
  config = load_config(droot)
  assert applied["state"] == "applied" and config.always_on and config.servers[0].name == "vps-vpn"
  assert subscription.load_state(droot / "private")["url"] == URL and applied["add_device"].endswith(" 22001")


def test_diagd_refreshes_only_with_a_vpn_route_and_reports_it(droot, monkeypatch):
  assert diagctl.main(["setup", "--import", blob(), "--always-on"], root=droot) == 0
  steps = []

  class FakeRefresher:
    def __init__(self, private, socks_port):
      self.socks_port = socks_port

    def step(self, active, struggling=False):
      steps.append((active, struggling, self.socks_port()))

  class Supervisor:
    def __init__(self, config, root):
      self.failures = 3

    def step(self, active):
      return {"state": "connecting"}

    def subscription_socks_port(self):
      return 10800

    def stop(self):
      pass

  class Egress:
    def __init__(self, config, root):
      pass

    def step(self):
      return {}

    def stop(self):
      pass

  run = dict(iterations=1, sleep=lambda s: None, supervisor_factory=Supervisor, egress_factory=Egress, wall_clock=lambda: NOW,
             refresher_factory=FakeRefresher)
  statuses = []
  monkeypatch.setattr(diagd, "write_status", lambda root, status: statuses.append(status))
  diagd.run(droot, **run)
  assert steps == [] and "vpn" not in statuses[0]  # no VPN route: the refresher never runs
  assert diagctl.main(["vpn", URL], root=droot) == 0
  subscription.save_state(droot / "private", {"url": URL, "links": GOOD, "ranked": [0]})
  statuses.clear()
  diagd.run(droot, **run)
  assert steps == [(True, True, 10800)]
  assert statuses[0]["vpn"] == {"servers": len(GOOD), "kept": 1, "error": None}


def test_subscription_transport_validates_without_server_fields():
  assert protocols.validate_transport({"protocol": "vpn-subscription", "address": "ignored"}) == {"protocol": "vpn-subscription"}
  assert os.path.basename(protocols.helper_command({"protocol": "vpn-subscription"}, "c.json")[0]) == "xray"


# --- one bad server must not stop the rest -------------------------------------------------------

def test_malformed_ss2022_key_is_skipped_and_vision_only_on_tcp():
  bad_key = "ss://2022-blake3-aes-128-gcm:c2VjcmV0c2VjcmV0c2VjcmV0@45.86.0.30:8389#18-byte-key"
  assert subscription.parse_links([bad_key]) == []
  ws_flow = f"vless://{UUID}@45.86.0.31:443?security=tls&sni=w.example.org&type=ws&path=%2F&flow=xtls-rprx-vision#ws-flow"
  user = subscription.parse_links([ws_flow])[0]["outbound"]["settings"]["vnext"][0]["users"][0]
  assert "flow" not in user


def test_xray_check_drops_only_the_servers_xray_refuses(tmp_path):
  nodes = subscription.parse_links(GOOD[:3])
  binary = tmp_path / "xray"
  binary.write_text("fake")
  runs = []

  def run(command, **kwargs):
    config = json.loads((tmp_path / ".vpn_check.json").read_text())
    runs.append(len(config["outbounds"]))
    bad = any(o["settings"].get("vnext", [{}])[0].get("address") == nodes[1]["address"] for o in config["outbounds"])
    return type("R", (), {"returncode": 1 if bad else 0})()
  assert subscription.check_with_xray(nodes, tmp_path, binary=binary, run=run) == [0, 2]
  assert runs == [3, 1, 1, 1] and not (tmp_path / ".vpn_check.json").exists()
  assert subscription.check_with_xray(nodes, tmp_path, binary=tmp_path / "none") == [0, 1, 2]  # no binary (PC): all pass


def test_refresher_keeps_spares_for_refused_servers(tmp_path):
  subscription.set_url(tmp_path, URL)
  r = subscription.Refresher(tmp_path, fetcher=lambda url, socks_port=None: GOOD, ranker=lambda nodes: [4, 3, 2, 1, 0],
                             checker=lambda nodes, private: [0, 2, 3], clock=Clock(),
                             thread_factory=lambda target: type("T", (), {"start": staticmethod(target), "is_alive": lambda s: False})())
  r.step(True)
  assert subscription.load_state(tmp_path)["ranked"] == [4, 2, 1]


@pytest.mark.skipif(not os.environ.get("XRAY_TEST_BINARY"), reason="set XRAY_TEST_BINARY to a real xray (linux amd64)")
def test_real_xray_accepts_every_parsed_server(tmp_path):
  from pathlib import Path
  nodes = subscription.parse_links(GOOD)
  assert subscription.check_with_xray(nodes[:8], tmp_path, binary=Path(os.environ["XRAY_TEST_BINARY"])) == list(range(8))
  assert subscription.check_with_xray(nodes[8:], tmp_path, binary=Path(os.environ["XRAY_TEST_BINARY"])) == [0]
