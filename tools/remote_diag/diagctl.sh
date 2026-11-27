#!/bin/sh
# Device wrapper: sh /data/openpilot/tools/remote_diag/diagctl.sh <command> [...]
# SSH sessions do not inherit the manager's PYTHONPATH; set it like launch_chffrplus.sh does.
OP_DIR="${OP_DIR:-/data/openpilot}"
export PYTHONPATH="$OP_DIR${PYTHONPATH:+:$PYTHONPATH}"
cd "$OP_DIR" || exit 1
exec python3 -m openpilot.sunnypilot.diag.diagctl "$@"
