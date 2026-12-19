"""Faster GPS start for the u-blox (pigeond): last known position, and the time only when it can be trusted.

Road logs 18-19.12.2026: no GPS fix for the first 1-2 minutes of every drive, so speed cameras ahead were
invisible. Two causes in the stock start-up:
- the time: pigeond sends the system time with 30 s accuracy whenever it is later than Feb 2025, but a comma
  that boots without internet starts at its 2025 default (2 July 2025 here); a time 17 months off with a
  30 s claim misleads the receiver;
- the position: none is given, although LastGPSPositionLLK holds where the car was parked.
Now the time goes only when it is not earlier than the moment the last position was saved (written with a
good clock), and the last position always goes, with a 20 km uncertainty (the car may have been moved).
"""
from __future__ import annotations

import datetime
import json
import os
import struct

POSITION_PARAM = "LastGPSPositionLLK"
POSITION_ACC_CM = 2_000_000          # 20 km
MAX_POSITION_AGE_DAYS = 365          # older than this: probably not a reliable anchor for the clock either


def _position_file(params) -> str | None:
  try:
    return params.get_param_path(POSITION_PARAM)
  except Exception:
    return None


def time_trusted(params, now: datetime.datetime | None = None) -> bool:
  """The system clock is at or after the time the last GPS position was saved (with a good clock)."""
  now = now or datetime.datetime.now()
  path = _position_file(params)
  if not path or not os.path.exists(path):
    return False
  saved = datetime.datetime.fromtimestamp(os.path.getmtime(path))
  return saved <= now <= saved + datetime.timedelta(days=MAX_POSITION_AGE_DAYS)


def last_position(params) -> tuple[float, float, float] | None:
  try:
    raw = params.get(POSITION_PARAM)
    pos = json.loads(raw) if raw else None
    lat, lon = float(pos["latitude"]), float(pos["longitude"])
    alt = float(pos.get("altitude", 0.0))
  except (TypeError, ValueError, KeyError, json.JSONDecodeError):
    return None
  if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
    return None
  return lat, lon, alt


def position_payload(lat: float, lon: float, alt: float, acc_cm: int = POSITION_ACC_CM) -> bytes:
  """UBX-MGA-INI-POS_LLH without checksum: header, length 20, type 1, version 0."""
  body = struct.pack("<BBxxiiiI", 0x01, 0x00, round(lat * 1e7), round(lon * 1e7), round(alt * 100), acc_cm)
  return b"\xB5\x62\x13\x40" + struct.pack("<H", len(body)) + body
