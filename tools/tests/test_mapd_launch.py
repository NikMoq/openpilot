"""run_mapd.sh: mapd gets the OSM route diagd writes after boot (restart on change), and stops with the manager."""
import json
import os
import signal
import subprocess
import time

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "sunnypilot" / "mapd" / "run_mapd.sh"
PROXY = "HTTPS_PROXY=socks5://127.0.0.1:1088\n"


def fake_mapd(tmp_path: Path, exit_code: int | None = None) -> tuple[Path, Path]:
  log = tmp_path / "starts.log"
  binary = tmp_path / "mapd"
  tail = f"exit {exit_code}" if exit_code is not None else "trap 'exit 0' TERM; while :; do sleep 0.05; done"
  binary.write_text(f"#!/bin/sh\necho \"$$ ${{HTTPS_PROXY:-direct}}\" >> '{log}'\n{tail}\n")
  binary.chmod(0o755)
  return binary, log


def wait_for(cond, timeout=5.0):
  end = time.monotonic() + timeout
  while time.monotonic() < end:
    if cond():
      return True
    time.sleep(0.05)
  return False


def starts(log: Path) -> list[list[str]]:
  return [line.split() for line in log.read_text().splitlines()] if log.exists() else []


def alive(pid: int) -> bool:
  try:
    os.kill(pid, 0)
  except ProcessLookupError:
    return False
  return Path(f"/proc/{pid}").exists() and "Z" not in Path(f"/proc/{pid}/stat").read_text().split()[2]


def test_route_written_after_start_restarts_mapd_through_the_proxy(tmp_path):
  binary, log = fake_mapd(tmp_path)
  env = tmp_path / "osm.env"  # no file at boot: diagd writes it later
  proc = subprocess.Popen(["bash", str(SCRIPT), str(env), str(binary), "0.1"])
  try:
    assert wait_for(lambda: len(starts(log)) == 1)
    assert starts(log)[0][1] == "direct"
    time.sleep(0.3)
    assert len(starts(log)) == 1  # unchanged route: no restarts
    env.write_text(PROXY)
    assert wait_for(lambda: len(starts(log)) == 2)
    first, second = starts(log)
    assert second[1] == "socks5://127.0.0.1:1088"
    assert wait_for(lambda: not alive(int(first[0])))
    env.write_text("")  # back to direct
    assert wait_for(lambda: len(starts(log)) == 3) and starts(log)[2][1] == "direct"
  finally:
    proc.send_signal(signal.SIGINT)  # the manager stops mapd with SIGINT
    assert proc.wait(timeout=5) == 0
  assert wait_for(lambda: not alive(int(starts(log)[-1][0])))


def test_proxy_present_at_boot_and_mapd_exit_code_is_kept(tmp_path):
  binary, log = fake_mapd(tmp_path, exit_code=3)
  env = tmp_path / "osm.env"
  env.write_text(PROXY)
  assert subprocess.run(["bash", str(SCRIPT), str(env), str(binary), "0.1"], timeout=5).returncode == 3
  assert [s[1] for s in starts(log)] == ["socks5://127.0.0.1:1088"]  # exited on its own: not restarted


def progress(done: int, total: int = 3780) -> str:
  return json.dumps({"total_files": total, "downloaded_files": done, "locations_to_download": ["RU"],
                     "location_details": {"RU": {"location_total_files": total, "location_downloaded_files": done}}})


@pytest.mark.parametrize("state, resumed", [("running", True), ("finished", False), ("stale", False), ("none", False)])
def test_route_change_during_a_download_asks_for_it_again(tmp_path, state, resumed):
  binary, log = fake_mapd(tmp_path)
  env, params_dir = tmp_path / "osm.env", tmp_path / "params"
  params_dir.mkdir()
  flag = params_dir / "OsmDbUpdatesCheck"
  proc = subprocess.Popen(["bash", str(SCRIPT), str(env), str(binary), "0.1"], env={**os.environ, "PARAMS_DIR": str(params_dir)})
  try:
    assert wait_for(lambda: len(starts(log)) == 1)
    if state != "none":
      (params_dir / "OSMDownloadProgress").write_text(progress(3780 if state == "finished" else 37))
    if state == "stale":
      old = (params_dir / "OSMDownloadProgress").stat().st_mtime - 600
      os.utime(params_dir / "OSMDownloadProgress", (old, old))
    env.write_text(PROXY)
    assert wait_for(lambda: len(starts(log)) == 2)
    if resumed:
      assert wait_for(lambda: flag.exists()) and flag.read_text() == "1"
      assert not list(params_dir.glob(".*"))  # written through a temp file, nothing left behind
    else:
      time.sleep(0.5)
      assert not flag.exists()
  finally:
    proc.send_signal(signal.SIGINT)
    assert proc.wait(timeout=5) == 0
