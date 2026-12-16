#!/usr/bin/env python3
"""Remote diagnostics daemon: relay tunnel and download bridge.

Tunnel active = a time-limited session (session.json) or always_on.
Bridge active = any download route (updates / osm) not set to direct.
Started/stopped by the process manager through SessionGate. Runs at normal
priority, holds no camera or control state, and writes status.json for the
UI/CLI. Config edits are picked up without a restart; a missing device key is
generated on first use.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from openpilot.sunnypilot.diag import diagctl, subscription
from openpilot.sunnypilot.diag.config import (ConfigError, atomic_write, config_stamp, diag_root, ensure_dirs, load_config,
                                              private_dir)
from openpilot.sunnypilot.diag.egress import EgressManager
from openpilot.sunnypilot.diag.protocols import SUBSCRIPTION
from openpilot.sunnypilot.diag.session import audit, session_remaining_s
from openpilot.sunnypilot.diag.transport import TunnelSupervisor, device_key, generate_device_key

LOOP_S = 2.
STRUGGLING_FAILURES = 2  # tunnel failures in a row that trigger an early re-rank of VPN servers
STATUS_HEARTBEAT_S = 20.
COUNTRY_EVERY_S = 30.  # ask Xray which VPN server it uses (a short CLI call)


def network_up(route_file: Path = Path("/proc/net/route")) -> bool:
  """A default route exists (phone hotspot / Wi-Fi joined). Without it nothing runs: no tunnel, no probes."""
  try:
    rows = [line.split() for line in route_file.read_text().splitlines()[1:]]
  except OSError:
    return True  # not Linux: assume online
  return any(len(row) > 2 and row[1] == "00000000" and row[0] != "lo" for row in rows)


def uses_subscription(config) -> bool:
  return config is not None and any(s.transport and s.transport["protocol"] == SUBSCRIPTION for s in config.servers)


_vpn_cache: dict = {}


def vpn_status(root: Path) -> dict:
  """Subscription summary for status.json; re-read only when the file changed (diagd loops every 2 s)."""
  path = subscription.state_path(private_dir(root))
  try:
    stamp = (str(path), path.stat().st_mtime_ns)
  except OSError:
    return {"servers": 0, "kept": 0, "error": "no_subscription"}
  if _vpn_cache.get("stamp") != stamp:
    state = subscription.load_state(private_dir(root))
    _vpn_cache.update(stamp=stamp, value={"servers": len(state.get("links", [])), "kept": len(state.get("ranked", [])),
                                          "error": state.get("error"),
                                          "refresh_h": round(float(state.get("refresh_s") or subscription.FETCH_EVERY_S) / 3600)})
  return dict(_vpn_cache["value"])


def write_status(root: Path, status: dict) -> None:
  atomic_write(root / "status.json", json.dumps(status, separators=(",", ":")).encode())


def run(root: Path | None = None, *, iterations: int | None = None, sleep=time.sleep, supervisor_factory=TunnelSupervisor,
        egress_factory=EgressManager, wall_clock=time.time,  # noqa: TID251 -- status timestamps are Unix time for the UI
        keygen=generate_device_key, refresher_factory=subscription.Refresher, network=network_up, country=None,
        clock=time.monotonic) -> None:
  root = ensure_dirs(root or diag_root())
  supervisor, egress, config, config_error, loaded_stamp, last = None, None, None, None, object(), None
  last_write = -float("inf")
  vpn_country, country_at, was_online = "", -float("inf"), True
  country = country or subscription.current_country
  refresher = refresher_factory(private_dir(root), socks_port=lambda: supervisor.subscription_socks_port() if supervisor else None)
  audit("diagd_start", root=root)
  try:
    count = 0
    while iterations is None or count < iterations:
      count += 1
      if diagctl.apply_route_request(root) == "vpn":  # choice made on the device screen
        refresher.poke()
      stamp = config_stamp(root)
      if stamp != loaded_stamp:
        loaded_stamp = stamp
        for component in (supervisor, egress):
          if component is not None:
            component.stop()  # Relays/keys/routes changed: rebuild with the new config.
        supervisor, egress, config = None, None, None
        try:
          config = load_config(root)
          supervisor = supervisor_factory(config, root)
          egress = egress_factory(config, root)
          config_error = None
          audit("config_loaded", root=root, relays=len(config.servers), always_on=config.always_on,
                egress=config.egress is not None)
        except ConfigError as error:
          config_error = str(error)
      if supervisor is not None and not device_key(root).is_file():
        try:
          keygen(root, comment=f"comma-diag-{config.device_name}")
          audit("device_key_generated", root=root)
        except Exception as error:
          audit("device_key_failed", root=root, error=type(error).__name__)
      remaining = session_remaining_s(root)
      always_on = bool(config is not None and config.always_on)
      online = network()
      if online != was_online:
        audit("network", root=root, online=online)
        was_online = online
      if supervisor is None:
        status = {"state": "config_error", "error": config_error}
      elif not online:
        # No internet (owner left the car with the phone): stop everything, retry nothing until it is back.
        supervisor.step(False)
        egress.stop_helper()
        status = {"state": "no_network", "relay": None, "failures": 0, "egress": {"bridge": "off", "routes": {}}}
        if uses_subscription(config):
          status["vpn"] = vpn_status(root)
        vpn_country = ""
      else:
        active = always_on or remaining > 0
        status = supervisor.step(active)
        status["egress"] = egress.step()
        if uses_subscription(config):
          refresher.step(active, struggling=supervisor.failures >= STRUGGLING_FAILURES)
          status["vpn"] = vpn_status(root)
          port = supervisor.subscription_socks_port()
          if port is None:
            vpn_country = ""
          elif clock() - country_at >= COUNTRY_EVERY_S:
            country_at = clock()
            vpn_country = country(private_dir(root), port)
          status["vpn"]["country"] = vpn_country
      status = {**status, "always_on": always_on, "remaining_s": round(remaining), "updated_at": round(wall_clock())}
      comparable = {key: value for key, value in status.items() if key != "updated_at"}
      # Rewrite on change, and as a heartbeat: the UI treats a status older than 60 s as "diagd not running".
      if comparable != last or wall_clock() - last_write >= STATUS_HEARTBEAT_S:
        write_status(root, status)
        last, last_write = comparable, wall_clock()
      sleep(LOOP_S)
  finally:
    for component in (supervisor, egress):
      if component is not None:
        component.stop()
    write_status(root, {"state": "stopped", "updated_at": round(wall_clock())})
    audit("diagd_stop", root=root)


def main() -> None:
  try:
    run()
  except KeyboardInterrupt:
    pass  # Manager stop (SIGINT); tunnel and bridge were closed in run()'s finally.


if __name__ == "__main__":
  main()
