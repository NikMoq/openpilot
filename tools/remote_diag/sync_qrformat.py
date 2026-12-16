#!/usr/bin/env python3
"""Copy sunnypilot/diag/qrformat.py into setup_relay.sh (the VPS gets a single file).

  python3 tools/remote_diag/sync_qrformat.py          # rewrite the embedded copy
  python3 tools/remote_diag/sync_qrformat.py --check  # exit 1 when it differs (tests do the same)
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "sunnypilot" / "diag" / "qrformat.py"
SCRIPT = ROOT / "tools" / "remote_diag" / "setup_relay.sh"
START, END = "cat > \"$1\" <<'QRFORMAT_PY'\n", "\nQRFORMAT_PY\n"


def embedded(script: str) -> str:
  begin = script.index(START) + len(START)
  return script[begin:script.index(END, begin)] + "\n"


def synced(script: str, module: str) -> str:
  begin = script.index(START) + len(START)
  end = script.index(END, begin)
  return script[:begin] + module.rstrip("\n") + script[end:]


def main(argv: list[str]) -> int:
  script = SCRIPT.read_text(encoding="utf-8")
  module = MODULE.read_text(encoding="utf-8")
  if "--check" in argv:
    return 0 if embedded(script) == module else 1
  SCRIPT.write_bytes(synced(script, module).encode("utf-8"))
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
