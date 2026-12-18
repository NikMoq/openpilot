"""The manager brings our remote-access processes (diagd, logpushd) back if they die, without spinning.

18.12.2026: diagd was stopped on the second car to re-read its tunnel port; the stock manager never starts
a dead process again, so the car stayed unreachable until someone rebooted it by hand.
process.py imports msgq/cereal, so the function is taken from the source and run with stubs."""
import ast
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / "system/manager/process.py").read_text(encoding="utf-8")
NAMES = {"REVIVE_IF_DEAD", "REVIVE_MIN_S", "_last_revive", "revive_if_dead"}


class _Clock:
  t = 1000.0

  def monotonic(self):
    return self.t


def _load():
  tree = ast.parse(SRC)
  body = [n for n in tree.body
          if (isinstance(n, ast.FunctionDef) and n.name in NAMES)
          or (isinstance(n, (ast.Assign, ast.AnnAssign)) and
              any(getattr(t, "id", None) in NAMES for t in (n.targets if isinstance(n, ast.Assign) else [n.target])))]
  clock = _Clock()
  ns = {"time": clock, "cloudlog": types.SimpleNamespace(warning=lambda msg: None), "ManagerProcess": object}
  exec(compile(ast.Module(body=body, type_ignores=[]), "process.py", "exec"), ns)
  return ns, clock


class _Proc:
  def __init__(self, name, exitcode):
    self.name = name
    self.proc = types.SimpleNamespace(exitcode=exitcode, pid=1)

  def stop(self, block=True):
    self.proc = None


def test_dead_diag_process_is_revived_but_not_more_than_once_per_interval():
  ns, clock = _load()
  p = _Proc("diagd", -9)
  assert ns["revive_if_dead"](p) and p.proc is None          # dead handle dropped: start() runs it again
  p.proc = types.SimpleNamespace(exitcode=1, pid=2)          # crashed again right away
  assert not ns["revive_if_dead"](p)                         # no spinning
  clock.t += ns["REVIVE_MIN_S"] + 0.1
  assert ns["revive_if_dead"](p)


def test_running_or_other_processes_are_left_alone():
  ns, _ = _load()
  assert not ns["revive_if_dead"](_Proc("diagd", None))       # still running
  assert not ns["revive_if_dead"](_Proc("controlsd", -9))     # stock behaviour for everything else
  assert set(ns["REVIVE_IF_DEAD"]) == {"diagd", "logpushd", "connectd"}


def test_ensure_running_revives_before_start():
  fn = SRC[SRC.index("def ensure_running"):SRC.index("REVIVE_IF_DEAD =")]
  assert "revive_if_dead(p)\n    p.start()" in fn
