"""Onroad CPU ceiling = hardware maximum, as AGNOS 20.x (agnos-builder#728 removed the 1.69 GHz downclock).

hardware.py imports device-native modules, so the function is taken from its source and run on a fake sysfs.
"""
import ast
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[2] / "system/hardware/tici/hardware.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def load_unlock():
  wanted = [n for n in TREE.body if (isinstance(n, ast.FunctionDef) and n.name == "unlock_cpu_max_freq")
            or (isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "CPU_POLICIES" for t in n.targets))]
  namespace = {"sudo_write": None}
  exec(compile(ast.Module(body=wanted, type_ignores=[]), "hardware.py", "exec"), namespace)
  return namespace["unlock_cpu_max_freq"]


def sysfs(root: Path, policy: str, hw_max: str, ceiling: str = "1689600") -> None:
  d = root / f"policy{policy}"
  d.mkdir(parents=True)
  (d / "cpuinfo_max_freq").write_text(hw_max + "\n")
  (d / "scaling_max_freq").write_text(ceiling + "\n")


def test_each_cluster_gets_its_hardware_maximum(tmp_path):
  sysfs(tmp_path, "0", "1766400")
  sysfs(tmp_path, "4", "2803200")
  writes = []
  load_unlock()(write=lambda value, path: writes.append((value, path)), cpufreq=str(tmp_path))
  assert writes == [("1766400", f"{tmp_path}/policy0/scaling_max_freq"), ("2803200", f"{tmp_path}/policy4/scaling_max_freq")]


def test_offline_or_odd_cluster_is_left_alone(tmp_path):
  sysfs(tmp_path, "0", "garbage")  # policy4 absent: big cluster offline
  writes = []
  load_unlock()(write=lambda value, path: writes.append((value, path)), cpufreq=str(tmp_path))
  assert writes == []


def test_unlocked_only_when_going_onroad():
  fn = next(n for n in ast.walk(TREE) if isinstance(n, ast.FunctionDef) and n.name == "set_power_save")
  calls = [n for n in ast.walk(fn) if isinstance(n, ast.If)
           and any(isinstance(c, ast.Call) and getattr(c.func, "id", None) == "unlock_cpu_max_freq" for c in ast.walk(n))]
  assert len(calls) == 1
  test = calls[0].test  # `if not powersave_enabled:`
  assert isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not) and test.operand.id == "powersave_enabled"
  assert "1689600" not in SOURCE  # no fixed downclock anywhere in our hardware layer
