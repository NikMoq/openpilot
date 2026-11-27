"""SunnylinkEnabled is a full master switch: no sunnylink process runs while it is off.

The manager module imports device-native dependencies (ARM64 Params binding,
cereal, sentry), so they are replaced with inert stubs; the logic under test is
pure Python process supervision.
"""
import importlib.util
import io
import signal
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


class FakeParams:
  values: dict = {}

  def get(self, key):
    return self.values.get(key)

  def get_bool(self, key):
    return self.values.get(key) in (True, '1', 1)

  def put(self, key, value):
    self.values[key] = value

  def remove(self, key):
    self.values.pop(key, None)


def _stub(name, **attrs):
  module = ModuleType(name)
  module.__dict__.update(attrs)
  return module


@pytest.fixture
def process_module(monkeypatch):
  log = SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None, exception=lambda *a, **k: None,
                        event=lambda *a, **k: None, warning=lambda *a, **k: None)
  stubs = {
    'setproctitle': _stub('setproctitle', setproctitle=lambda *_: None),
    'cereal': _stub('cereal', car=SimpleNamespace(CarParams=object), log=SimpleNamespace()),
    'cereal.messaging': _stub('cereal.messaging'),
    'openpilot': _stub('openpilot', __path__=[]),
    'openpilot.system': _stub('openpilot.system', __path__=[]),
    'openpilot.system.sentry': _stub('openpilot.system.sentry'),
    'openpilot.common': _stub('openpilot.common', __path__=[]),
    'openpilot.common.basedir': _stub('openpilot.common.basedir', BASEDIR=str(ROOT)),
    'openpilot.common.params': _stub('openpilot.common.params', Params=FakeParams),
    'openpilot.common.swaglog': _stub('openpilot.common.swaglog', cloudlog=log),
    'openpilot.common.watchdog': _stub('openpilot.common.watchdog', WATCHDOG_FN='/dev/null'),
  }
  stubs['cereal'].messaging = stubs['cereal.messaging']
  for name, module in stubs.items():
    monkeypatch.setitem(sys.modules, name, module)
  spec = importlib.util.spec_from_file_location('process_under_test', ROOT / 'system/manager/process.py')
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  FakeParams.values = {}
  return module


def enabled_switch(started, params, CP):
  return bool(params.get_bool('SunnylinkEnabled'))


class Recorder:
  def __init__(self, monkeypatch, module, alive=()):
    self.spawned, self.killed, self.alive = [], [], set(alive)
    monkeypatch.setattr(module.subprocess, 'Popen', self.popen)
    monkeypatch.setattr(module.os, 'kill', self.kill)
    monkeypatch.setattr(module.os, 'killpg', lambda pid, sig: self.killed.append((pid, sig)), raising=False)
    monkeypatch.setattr(module.os, 'setpgrp', lambda: None, raising=False)
    real_open = open

    def fake_open(path, *args, **kwargs):
      if str(path).startswith('/proc/'):
        return io.StringIO('python -m sunnypilot.sunnylink.athena.manage_sunnylinkd')
      if str(path) == '/dev/null':
        return io.StringIO()  # Popen is faked; real handles would leak.
      return real_open(path, *args, **kwargs)
    monkeypatch.setattr('builtins.open', fake_open)

  def popen(self, command, **_kwargs):
    self.spawned.append(command)
    pid = 4242 + len(self.spawned)
    self.alive.add(pid)
    return SimpleNamespace(pid=pid)

  def kill(self, pid, sig):
    if pid not in self.alive:
      raise ProcessLookupError(pid)


def daemon(module):
  return module.DaemonProcess('manage_sunnylinkd', 'sunnypilot.sunnylink.athena.manage_sunnylinkd', 'SunnylinkdPid',
                              should_run=enabled_switch)


def test_disabled_switch_never_starts_sunnylink(process_module, monkeypatch):
  recorder = Recorder(monkeypatch, process_module)
  FakeParams.values['SunnylinkEnabled'] = '0'
  running = process_module.ensure_running([daemon(process_module)], started=True, params=FakeParams())
  assert running == [] and recorder.spawned == []


def test_enable_starts_once_and_disable_tears_down_process_group(process_module, monkeypatch):
  recorder = Recorder(monkeypatch, process_module)
  proc = daemon(process_module)
  FakeParams.values['SunnylinkEnabled'] = '1'
  for _ in range(3):
    process_module.ensure_running([proc], started=False, params=FakeParams())
  assert len(recorder.spawned) == 1
  pid = FakeParams.values['SunnylinkdPid']
  FakeParams.values['SunnylinkEnabled'] = '0'
  process_module.ensure_running([proc], started=False, params=FakeParams())
  assert recorder.killed == [(pid, signal.SIGTERM)]
  assert 'SunnylinkdPid' not in FakeParams.values


def test_enabled_daemon_survives_manager_shutdown(process_module, monkeypatch):
  recorder = Recorder(monkeypatch, process_module)
  proc = daemon(process_module)
  FakeParams.values['SunnylinkEnabled'] = '1'
  process_module.ensure_running([proc], started=False, params=FakeParams())
  proc.stop(block=True)  # manager_cleanup path
  assert recorder.killed == [] and 'SunnylinkdPid' in FakeParams.values


def test_ungated_daemon_keeps_original_always_on_behavior(process_module, monkeypatch):
  recorder = Recorder(monkeypatch, process_module)
  athena = process_module.DaemonProcess('manage_athenad', 'system.athena.manage_athenad', 'AthenadPid')
  FakeParams.values['SunnylinkEnabled'] = '0'
  assert athena.should_run(False, FakeParams(), None)
  process_module.ensure_running([athena], started=False, params=FakeParams())
  athena.stop()
  assert len(recorder.spawned) == 1 and recorder.killed == []


def test_process_config_gates_every_sunnylink_process():
  source = (ROOT / 'system/manager/process_config.py').read_text(encoding='utf-8')
  assert 'DaemonProcess("manage_sunnylinkd"' in source and 'should_run=sunnylink_enabled_shim' in source
  utils = (ROOT / 'sunnypilot/sunnylink/utils.py').read_text(encoding='utf-8')
  # Every other sunnylink process predicate requires SunnylinkEnabled.
  assert 'return is_sunnylink_enabled and is_registered and not is_on_temporary_fault' in utils
  assert 'return is_sunnylink_enabled and not is_registered and not is_on_temporary_fault' in utils
