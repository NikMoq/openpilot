#!/usr/bin/env python3
"""Live values from the running car, chosen from the PC over the diagnostics SSH channel.

  ssh comma-car "sh /data/openpilot/tools/remote_diag/watch.sh lat"
  ssh comma-car "sh /data/openpilot/tools/remote_diag/watch.sh carState.steeringAngleDeg carControl.actuators.torque --hz 20" > turn.csv
  ssh comma-car "sh /data/openpilot/tools/remote_diag/watch.sh --list carState"        # field names of a service
  ssh comma-car "sh /data/openpilot/tools/remote_diag/watch.sh lat --out /data/diag/watch/turn.csv --duration 600"   # keep on the device too

Built to cost the device nearly nothing: it runs only while somebody watches (no daemon), subscribes
only to the services of the requested fields with conflate (the newest message only, nothing
queues up), samples at --hz (default 10, max 20) and runs at the lowest CPU priority. Switching
to other values = Ctrl+C and start again with other fields. Full-rate everything (all CAN frames,
every controls step) is already in the drive logs (rlog) that loggerd writes anyway; pull those for
deep analysis instead of watching at high rate.

Output: CSV (header once) or JSON lines (--json); "t" is seconds since start.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import OrderedDict
from pathlib import Path

MAX_HZ = 20.
DEFAULT_HZ = 10.
OUT_MAX_BYTES = 64 * 1024 * 1024
WATCH_NICE = 19
SHM = Path("/dev/shm")
MSGQ_MAX_READERS = 15  # msgq_repo/msgq/msgq.h NUM_READERS
READERS_SPARE = 1      # keep one slot free for an openpilot process that restarts
# High-rate or large messages: decoding them at 10-20 Hz is real work on the device.
HEAVY = ("can", "sendcan", "modelV2", "roadCameraState", "driverCameraState", "wideRoadCameraState", "liveTracks",
         "radarState", "uiPlan", "driverStateV2", "qcomGnss", "ubloxRaw")

PRESETS = OrderedDict([
  # Lateral: what the car does, what openpilot asks, what actually went out, and the learned model.
  ("lat", ["carState.vEgo", "carState.steeringAngleDeg", "carState.steeringRateDeg", "carState.steeringTorque",
           "carState.steeringTorqueEps", "carState.steeringPressed", "carState.steerFaultTemporary",
           "carState.steerFaultPermanent", "carState.yawRate",
           "carControl.latActive", "carControl.actuators.torque", "carControl.actuators.steeringAngleDeg",
           "carControl.actuators.curvature", "carOutput.actuatorsOutput.torque", "carOutput.actuatorsOutput.steeringAngleDeg",
           "carOutput.actuatorsOutput.torqueOutputCan",
           "controlsState.curvature", "controlsState.desiredCurvature", "selfdriveState.active",
           "liveParameters.steerRatio", "liveParameters.stiffnessFactor", "liveParameters.angleOffsetDeg"]),
  ("torque", ["carState.vEgo", "carState.steeringAngleDeg", "carState.steeringTorque", "carState.steeringTorqueEps",
              "carControl.actuators.torque", "carOutput.actuatorsOutput.torqueOutputCan",
              "controlsState.lateralControlState.torqueState.error", "controlsState.lateralControlState.torqueState.p",
              "controlsState.lateralControlState.torqueState.i", "controlsState.lateralControlState.torqueState.f",
              "controlsState.lateralControlState.torqueState.output", "controlsState.lateralControlState.torqueState.saturated",
              "controlsState.lateralControlState.torqueState.actualLateralAccel",
              "controlsState.lateralControlState.torqueState.desiredLateralAccel",
              "liveTorqueParameters.latAccelFactorFiltered", "liveTorqueParameters.frictionCoefficientFiltered"]),
  ("long", ["carState.vEgo", "carState.aEgo", "carState.gasPressed", "carState.brakePressed", "carState.cruiseState.speed",
            "carControl.longActive", "carControl.actuators.accel", "carOutput.actuatorsOutput.accel",
            "longitudinalPlan.speeds", "selfdriveState.active"]),
  ("health", ["deviceState.cpuUsagePercent", "deviceState.memoryUsagePercent", "deviceState.maxTempC",
              "deviceState.thermalStatus", "deviceState.freeSpacePercent", "deviceState.networkType",
              "pandaStates.ignitionLine", "selfdriveState.alertText1"]),
])


def parse_fields(items: list[str]) -> list[str]:
  fields = []
  for item in items:
    for name in PRESETS.get(item, [item]):
      parts = name.split(".")
      if len(parts) < 2 or not all(p.replace("_", "").isalnum() for p in parts):
        raise ValueError(f"field must be service.field[.subfield]: {name!r}")
      if name not in fields:
        fields.append(name)
  if not fields:
    raise ValueError("no fields: give a preset (" + ", ".join(PRESETS) + ") or service.field names")
  return fields


def services_of(fields: list[str]) -> list[str]:
  return list(OrderedDict.fromkeys(f.split(".", 1)[0] for f in fields))


def msgq_readers(service: str, shm: Path | None = None) -> int | None:
  """Reader slots a msgq queue has handed out (msgq_header_t.num_readers, the first 8 bytes); None if unknown."""
  prefix = os.environ.get("OPENPILOT_PREFIX")
  shm = SHM if shm is None else shm
  path = (shm / prefix / service) if prefix else (shm / service)
  try:
    with open(path, "rb") as f:
      head = f.read(8)
  except OSError:
    return None
  return int.from_bytes(head, sys.byteorder) if len(head) == 8 else None


def crowded_services(services: list[str], readers=None) -> dict[str, int]:
  """Services where one more subscriber would leave no spare slot.

  msgq gives a queue at most MSGQ_MAX_READERS readers and never frees a slot; one reader too many evicts
  every subscriber, they reconnect one by one and evict each other again. carState in sunnypilot already
  has all 15 taken by openpilot itself: watching it broke calibrationd -> locationd -> lateral control.
  """
  crowded = {}
  for service in services:
    count = (readers or msgq_readers)(service)
    if count is not None and count >= MSGQ_MAX_READERS - READERS_SPARE:
      crowded[service] = count
  return crowded


def plain(value):
  """capnp value -> JSON-friendly (lists keep at most 8 items: e.g. plan speeds)."""
  if isinstance(value, bool) or value is None:
    return value
  if isinstance(value, (int, float)):
    return round(value, 4) if isinstance(value, float) else value
  if isinstance(value, (str, bytes)):
    return value if isinstance(value, str) else value.hex()[:64]
  if hasattr(value, "to_dict"):  # whole struct asked for
    return value.to_dict()
  try:
    items = list(value)
  except TypeError:
    return str(value)  # capnp enum and other scalars
  return [plain(v) for v in items[:8]]


def extract(message, path: list[str]):
  """message.a.b.c; a list of structs on the way (pandaStates) means its first element; None if absent."""
  value = message
  for part in path:
    if isinstance(value, dict):
      value = value.get(part)
    else:
      try:
        value = getattr(value, part)
      except AttributeError:
        try:
          value = getattr(next(iter(value)), part)  # list of structs (pandaStates): the first one
        except Exception:
          return None
      except Exception:  # unset union member and other capnp errors
        return None
    if value is None:
      return None
  return plain(value)


class Watcher:
  def __init__(self, fields: list[str], *, sub_sock, recv, clock=time.monotonic):
    self.fields = fields
    self.paths = {f: f.split(".") for f in fields}
    self.socks = {service: sub_sock(service) for service in services_of(fields)}
    self.latest: dict = {}
    self._recv, self._clock = recv, clock
    self.start = clock()

  def sample(self) -> dict:
    for service, sock in self.socks.items():
      event = self._recv(sock)  # conflated socket: newest message or None
      if event is not None:
        self.latest[service] = getattr(event, service)
    row = {"t": round(self._clock() - self.start, 3)}
    for field, path in self.paths.items():
      message = self.latest.get(path[0])
      row[field] = None if message is None else extract(message, path[1:])
    return row


def csv_line(values) -> str:
  out = []
  for value in values:
    if value is None:
      out.append("")
    elif isinstance(value, (list, dict)):
      out.append('"' + json.dumps(value, separators=(",", ":")).replace('"', '""') + '"')
    else:
      text = str(value)
      out.append('"' + text.replace('"', '""') + '"' if any(c in text for c in ',"\n') else text)
  return ",".join(out)


class Output:
  """stdout (to the PC through SSH) and optionally a size-capped file on the device."""
  def __init__(self, fields, as_json: bool, stream=sys.stdout, path: Path | None = None, max_bytes: int = OUT_MAX_BYTES):
    self.fields, self.as_json, self.stream, self.max_bytes = fields, as_json, stream, max_bytes
    self.file = None
    self.written = 0
    if path is not None:
      path.parent.mkdir(parents=True, exist_ok=True)
      self.file = open(path, "a", encoding="utf-8")
    if not as_json:
      self._write(csv_line(["t", *fields]))

  def _write(self, line: str) -> None:
    if self.stream is not None:
      try:
        self.stream.write(line + "\n")
        self.stream.flush()
      except (BrokenPipeError, OSError):
        self.stream = None  # SSH dropped: keep writing the device file if there is one
    if self.file is not None and self.written < self.max_bytes:
      self.file.write(line + "\n")
      self.written += len(line) + 1

  def row(self, row: dict) -> None:
    self._write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) if self.as_json
                else csv_line([row["t"], *(row[f] for f in self.fields)]))

  @property
  def alive(self) -> bool:
    return self.stream is not None or (self.file is not None and self.written < self.max_bytes)

  def close(self) -> None:
    if self.file is not None:
      self.file.close()


def list_fields(service: str, new_message) -> list[str]:
  """Field names (one level of nesting) from an empty message of the service."""
  data = getattr(new_message(service), service).to_dict(verbose=True) if new_message else {}
  names = []
  for key, value in sorted(data.items()):
    if isinstance(value, dict):
      names += [f"{service}.{key}.{sub}" for sub in sorted(value)]
    else:
      names.append(f"{service}.{key}")
  return names


def run(fields, *, hz: float, duration: float | None, output: Output, sub_sock, recv, sleep=time.sleep,
        clock=time.monotonic) -> int:
  watcher = Watcher(fields, sub_sock=sub_sock, recv=recv, clock=clock)
  period = 1. / min(max(hz, 0.2), MAX_HZ)
  next_tick, rows = clock(), 0
  try:
    while output.alive and (duration is None or clock() - watcher.start < duration):
      output.row(watcher.sample())
      rows += 1
      next_tick += period
      delay = next_tick - clock()
      if delay > 0:
        sleep(delay)
      else:
        next_tick = clock()  # fell behind (busy device): skip ticks instead of bursting
  except KeyboardInterrupt:
    pass
  finally:
    output.close()
  return rows


def main(argv=None) -> int:
  parser = argparse.ArgumentParser(prog="watch", description="Живые параметры comma (по SSH с ПК)")
  parser.add_argument("fields", nargs="*", help="пресет (" + ", ".join(PRESETS) + ") и/или поля service.field")
  parser.add_argument("--hz", type=float, default=DEFAULT_HZ, help=f"частота строк (до {MAX_HZ:g})")
  parser.add_argument("--duration", type=float, default=None, help="секунд, затем выход")
  parser.add_argument("--json", action="store_true", help="JSON-строки вместо CSV")
  parser.add_argument("--out", type=Path, default=None, help="ещё и в файл на comma (до 64 МБ)")
  parser.add_argument("--list", metavar="SERVICE", default=None, help="показать поля сервиса")
  parser.add_argument("--presets", action="store_true", help="показать пресеты")
  parser.add_argument("--allow-heavy", action="store_true", help="разрешить тяжёлые сервисы (" + ", ".join(HEAVY[:4]) + ", ...)")
  args = parser.parse_args(argv)
  if args.presets:
    for name, fields in PRESETS.items():
      print(f"{name}: " + " ".join(fields))
    return 0
  if args.list:
    import cereal.messaging as messaging
    print("\n".join(list_fields(args.list, messaging.new_message)))
    return 0
  try:
    fields = parse_fields(args.fields)
  except ValueError as error:
    print(f"Ошибка: {error}", file=sys.stderr)
    return 2
  heavy = [s for s in services_of(fields) if s in HEAVY]
  if heavy and not args.allow_heavy:
    print(f"Тяжёлые сервисы {heavy}: нагружают comma; добавьте --allow-heavy или берите их из rlog", file=sys.stderr)
    return 2
  crowded = crowded_services(services_of(fields))
  if crowded:
    names = ", ".join(f"{s} ({n} из {MSGQ_MAX_READERS})" for s, n in crowded.items())
    print(f"Пропущены поля {', '.join(crowded)}: заняты места подписчиков {names}; "
          + "лишний подписчик сбрасывает всех и ломает руление — эти значения берите из rlog", file=sys.stderr)
    fields = [f for f in fields if f.split(".", 1)[0] not in crowded]
    if not fields:
      return 2
  import cereal.messaging as messaging
  try:
    os.nice(WATCH_NICE)
  except OSError:
    pass
  output = Output(fields, args.json, path=args.out)
  run(fields, hz=args.hz, duration=args.duration, output=output,
      sub_sock=lambda service: messaging.sub_sock(service, conflate=True, timeout=0),
      recv=messaging.recv_one_or_none)
  return 0


if __name__ == "__main__":
  sys.exit(main())
