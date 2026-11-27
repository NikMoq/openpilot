"""Route device downloads (updates from GitHub, OSM maps) direct or through the bridge.

Per destination the owner chooses direct / bridge / auto (bridge when its
helper is up, otherwise direct). The bridge is a persistent local Xray or
Hysteria2 client (SOCKS5 on 127.0.0.1:<socks_port>) on one transport relay.

  updates -> git config of the openpilot checkout, scoped to https://github.com/
             (used by the stock updater's git fetch/ls-remote)
  osm     -> environment file sourced by the mapd launcher (Go honours
             HTTPS_PROXY=socks5://...); takes effect when mapd (re)starts
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from openpilot.sunnypilot.diag.config import DiagConfig, atomic_write, diag_root, private_dir
from openpilot.sunnypilot.diag.devops import openpilot_dir
from openpilot.sunnypilot.diag.session import audit
from openpilot.sunnypilot.diag.transport import Helper

RETRY_S = 30.
GIT_KEY = "http.https://github.com/.proxy"


def osm_env_path(root: Path | None = None) -> Path:
  return (root or diag_root()) / "egress" / "osm.env"


def needs_bridge(config: DiagConfig | None) -> bool:
  return bool(config is not None and config.egress is not None and
              any(mode != "direct" for _, mode in config.egress.routes))


def _git_set(repo: Path, url: str | None) -> None:
  if url is None:
    result = subprocess.run(["git", "config", "--local", "--unset-all", GIT_KEY], cwd=repo, capture_output=True, timeout=10)
    if result.returncode not in (0, 5):  # 5: key was not set
      raise OSError("git config unset failed")
  else:
    subprocess.run(["git", "config", "--local", GIT_KEY, url], cwd=repo, check=True, capture_output=True, timeout=10)


class EgressManager:
  def __init__(self, config: DiagConfig, root: Path | None = None, *, helper_factory=None, repo: Path | None = None,
               git_set=_git_set, clock=time.monotonic):
    self.config, self.root = config, root or diag_root()
    self.egress = config.egress
    self.relay = next(s for s in config.servers if s.name == self.egress.relay) if self.egress else None
    self._helper_factory = helper_factory or (lambda transport, port, path: Helper(transport, port, path))
    self._repo, self._git_set, self._clock = repo or openpilot_dir(), git_set, clock
    self.helper = None
    self._next_try = -float("inf")
    self._applied = {}

  def _proxy_url(self, scheme: str) -> str:
    return f"{scheme}://127.0.0.1:{self.egress.socks_port}"

  def _ensure_helper(self) -> bool:
    if self.helper is not None and self.helper.alive():
      return True
    if self.helper is not None:
      audit("bridge_down", root=self.root, relay=self.relay.name)
      self.helper.stop()
      self.helper = None
    if self._clock() < self._next_try:
      return False
    helper = self._helper_factory(self.relay.transport, self.egress.socks_port,
                                  private_dir(self.root) / f"bridge_{self.relay.name}.json")
    try:
      helper.start()
    except OSError as error:
      self._next_try = self._clock() + RETRY_S
      audit("bridge_failed", root=self.root, relay=self.relay.name, error=type(error).__name__)
      return False
    self.helper = helper
    audit("bridge_up", root=self.root, relay=self.relay.name, port=self.egress.socks_port)
    return True

  def effective(self, bridge_up: bool) -> dict:
    routes = {}
    for name in ("updates", "osm"):
      mode = self.egress.route(name) if self.egress else "direct"
      routes[name] = "bridge" if mode == "bridge" or (mode == "auto" and bridge_up) else "direct"
    return routes

  def _apply(self, routes: dict) -> None:
    if routes.get("updates") != self._applied.get("updates"):
      try:
        self._git_set(self._repo, self._proxy_url("socks5h") if routes["updates"] == "bridge" else None)
        self._applied["updates"] = routes["updates"]
        audit("route", root=self.root, target="updates", via=routes["updates"])
      except (OSError, subprocess.SubprocessError) as error:
        audit("route_failed", root=self.root, target="updates", error=type(error).__name__)
    if routes.get("osm") != self._applied.get("osm"):
      lines = ""
      if routes["osm"] == "bridge":
        url = self._proxy_url("socks5")
        lines = "".join(f"{key}={url}\n" for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy"))
        lines += "NO_PROXY=localhost,127.0.0.1\n"
      atomic_write(osm_env_path(self.root), lines.encode(), 0o644)
      self._applied["osm"] = routes["osm"]
      audit("route", root=self.root, target="osm", via=routes["osm"])

  def step(self) -> dict:
    if not needs_bridge(self.config):
      self.stop_helper()
      routes = self.effective(False)
      self._apply(routes)
      return {"bridge": "off", "routes": routes}
    up = self._ensure_helper()
    routes = self.effective(up)
    self._apply(routes)
    return {"bridge": "up" if up else "down", "routes": routes}

  def stop_helper(self) -> None:
    helper, self.helper = self.helper, None
    if helper is not None:
      helper.stop()

  def stop(self) -> None:
    """diagd exits: nothing serves the proxy any more, so every route goes direct."""
    self.stop_helper()
    self._apply({"updates": "direct", "osm": "direct"})
