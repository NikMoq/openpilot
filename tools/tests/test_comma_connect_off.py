"""The clone has no comma Connect: athenad, uploads and stats to comma never run (process_config gates them off).

process_config imports device-native modules, so its source is checked; stopping an already running gated
daemon is covered by test_sunnylink_master_switch (DaemonProcess.stop with a False predicate).
"""
import ast
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[2] / "system/manager/process_config.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
CONNECT = {"manage_athenad", "uploader", "statsd"}


def process_calls():
  for node in ast.walk(TREE):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.endswith("Process") and node.args:
      name = node.args[0]
      if isinstance(name, ast.Constant) and isinstance(name.value, str):
        yield name.value, node


def gates(node: ast.Call) -> set[str]:
  """Names used in the run condition: the third positional argument or should_run=."""
  exprs = node.args[2:3] + [k.value for k in node.keywords if k.arg == "should_run"]
  return {n.id for e in exprs for n in ast.walk(e) if isinstance(n, ast.Name)}


def test_comma_connect_gate_is_always_off():
  fn = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "comma_connect")
  returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return)]
  assert len(returns) == 1 and isinstance(returns[0].value, ast.Constant) and returns[0].value.value is False


def test_every_connect_process_is_gated_off():
  found = {name: node for name, node in process_calls() if name in CONNECT}
  assert set(found) == CONNECT
  for name, node in found.items():
    assert "comma_connect" in gates(node), name
  athenad = found["manage_athenad"]
  assert any(k.arg == "should_run" for k in athenad.keywords)  # gated daemon: a running one is stopped too


def test_nothing_else_is_switched_off_by_it():
  assert {name for name, node in process_calls() if "comma_connect" in gates(node)} == CONNECT
