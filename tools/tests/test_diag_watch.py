"""Live values over SSH (diag/watch.py): fields, presets against the real cereal schema, light sampling."""
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

import test_remote_diag  # noqa: F401 -- installs the openpilot.sunnypilot module stubs
from openpilot.sunnypilot.diag import watch

ROOT = Path(__file__).resolve().parents[2]


def load_log_schema():
  capnp = pytest.importorskip("capnp")
  # Own parser: other tests may already have loaded cereal into the global one (duplicate schema IDs).
  return capnp.SchemaParser().load(str(ROOT / "cereal" / "log.capnp"),
                                   imports=[str(ROOT / "cereal"), str(ROOT / "cereal" / "include"),
                                            str(ROOT / "opendbc_repo" / "opendbc" / "car")])


def resolve(log, field):
  """Walk an empty Event builder along the field path: raises if any name is not in the schema."""
  service, *parts = field.split(".")
  event = log.Event.new_message()
  try:
    node = event.init(service)
  except Exception:
    node = event.init(service, 1)[0]  # list services (pandaStates)
  for part in parts:
    try:
      node = getattr(node, part)
    except Exception:
      node = node.init(part)  # unset union member (lateralControlState.torqueState)
  return node


@pytest.mark.parametrize("preset", list(watch.PRESETS))
def test_every_preset_field_exists_in_the_cereal_schema(preset):
  log = load_log_schema()
  for field in watch.PRESETS[preset]:
    resolve(log, field)
  assert not [s for s in watch.services_of(watch.PRESETS[preset]) if s in watch.HEAVY]  # presets stay light


def test_fields_presets_and_services():
  fields = watch.parse_fields(["lat", "carState.vEgo", "deviceState.maxTempC"])
  assert fields[0] == "carState.vEgo" and fields.count("carState.vEgo") == 1 and fields[-1] == "deviceState.maxTempC"
  assert watch.services_of(fields)[:3] == ["carState", "carControl", "carOutput"]
  for bad in (["vEgo"], ["carState.v-Ego"], []):
    with pytest.raises(ValueError):
      watch.parse_fields(bad)


def test_extract_handles_nesting_lists_unions_and_absence():
  class Union:
    @property
    def torqueState(self):
      raise RuntimeError("inactive union member")
  msg = NS(vEgo=12.345678, actuators=NS(torque=-0.5), speeds=[1.0, 2.0] * 10, lateralControlState=Union(),
           state=NS(to_dict=lambda: {"a": 1}))
  assert watch.extract(msg, ["vEgo"]) == 12.3457
  assert watch.extract(msg, ["actuators", "torque"]) == -0.5
  assert watch.extract(msg, ["speeds"]) == [1.0, 2.0] * 4  # long lists trimmed to 8
  assert watch.extract(msg, ["lateralControlState", "torqueState", "p"]) is None
  assert watch.extract(msg, ["missing"]) is None
  assert watch.extract(msg, ["state"]) == {"a": 1}
  assert watch.extract([NS(ignitionLine=True)], ["ignitionLine"]) is True  # pandaStates: first panda
  assert watch.extract([], ["ignitionLine"]) is None


class FakeBus:
  def __init__(self, messages):
    self.messages, self.subscribed = messages, []

  def sub_sock(self, service):
    self.subscribed.append(service)
    return service

  def recv(self, sock):
    queue = self.messages.get(sock, [])
    return NS(**{sock: queue.pop(0)}) if queue else None


class Clock:
  def __init__(self):
    self.now = 100.

  def __call__(self):
    return self.now

  def sleep(self, seconds):
    self.now += seconds


def test_sampling_is_paced_keeps_last_value_and_stops_on_time():
  bus = FakeBus({"carState": [NS(vEgo=1.0), NS(vEgo=2.0)], "carControl": [NS(latActive=True)]})
  clock, stream = Clock(), io.StringIO()
  output = watch.Output(["carState.vEgo", "carControl.latActive"], as_json=False, stream=stream)
  rows = watch.run(["carState.vEgo", "carControl.latActive"], hz=50, duration=1.0, output=output, sub_sock=bus.sub_sock,
                   recv=bus.recv, sleep=clock.sleep, clock=clock)
  lines = stream.getvalue().splitlines()
  assert bus.subscribed == ["carState", "carControl"] and rows in (20, 21)  # capped at MAX_HZ (float clock edge)
  assert lines[0] == "t,carState.vEgo,carControl.latActive"
  assert lines[1] == "0.0,1.0,True" and lines[2] == "0.05,2.0,True" and lines[-1].endswith(",2.0,True")  # newest value kept


def test_json_output_file_copy_and_dropped_ssh(tmp_path):
  class Broken(io.StringIO):
    def write(self, text):
      raise BrokenPipeError
  bus = FakeBus({"carState": [NS(vEgo=3.0)]})
  clock = Clock()
  output = watch.Output(["carState.vEgo"], as_json=True, stream=Broken(), path=tmp_path / "w" / "turn.jsonl", max_bytes=200)
  rows = watch.run(["carState.vEgo"], hz=10, duration=None, output=output, sub_sock=bus.sub_sock, recv=bus.recv,
                   sleep=clock.sleep, clock=clock)
  saved = (tmp_path / "w" / "turn.jsonl").read_text().splitlines()
  assert json.loads(saved[0]) == {"t": 0.0, "carState.vEgo": 3.0}
  assert 0 < rows < 20  # stopped once SSH was gone and the device file reached its cap


def test_csv_quotes_lists_and_text():
  assert watch.csv_line([1, None, [1, 2], "a,b", True]) == '1,,"[1,2]","a,b",True'


def test_heavy_services_need_consent(capsys):
  assert watch.main(["can.src"]) == 2  # refused before anything subscribes and "--allow-heavy" in capsys.readouterr().err
  assert watch.main(["--presets"]) == 0 and "lat:" in capsys.readouterr().out


def queue(shm: Path, service: str, readers: int) -> None:
  shm.mkdir(parents=True, exist_ok=True)
  (shm / service).write_bytes(readers.to_bytes(8, "little") + bytes(64))


def test_msgq_reader_slots_are_read_from_the_queue_header(tmp_path, monkeypatch):
  monkeypatch.delenv("OPENPILOT_PREFIX", raising=False)
  queue(tmp_path, "carState", 15)
  assert watch.msgq_readers("carState", tmp_path) == 15
  assert watch.msgq_readers("noQueueYet", tmp_path) is None
  monkeypatch.setenv("OPENPILOT_PREFIX", "pfx")
  queue(tmp_path / "pfx", "carState", 3)
  assert watch.msgq_readers("carState", tmp_path) == 3


def test_full_services_are_never_subscribed():
  counts = {"carState": 15, "pandaStates": 14, "carControl": 13}
  assert watch.crowded_services(["carState", "pandaStates", "carControl", "absent"], readers=counts.get) == \
    {"carState": 15, "pandaStates": 14}  # one more reader would leave no spare slot (msgq evicts everyone at 16)


def test_main_drops_full_services_before_subscribing(tmp_path, monkeypatch, capsys):
  monkeypatch.setattr(watch, "SHM", tmp_path)
  monkeypatch.delenv("OPENPILOT_PREFIX", raising=False)
  queue(tmp_path, "carState", 15)
  queue(tmp_path, "carControl", 6)
  subscribed = []
  monkeypatch.setitem(sys.modules, "cereal.messaging", NS(sub_sock=lambda s, **kw: subscribed.append(s), recv_one_or_none=None))
  monkeypatch.setattr(watch, "run", lambda fields, *, sub_sock, **kw: [sub_sock(s) for s in watch.services_of(fields)] and 0)
  monkeypatch.setattr(watch.os, "nice", lambda n: 0)

  assert watch.main(["carState.vEgo"]) == 2  # nothing left to watch: refused before anything subscribes
  assert "carState (15 из 15)" in capsys.readouterr().err and subscribed == []

  assert watch.main(["carState.vEgo", "carControl.latActive"]) == 0  # the rest is still watched
  assert subscribed == ["carControl"] and "rlog" in capsys.readouterr().err
