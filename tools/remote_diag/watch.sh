#!/bin/sh
# Live values on the device: sh /data/openpilot/tools/remote_diag/watch.sh lat [--hz 10] [...]
# Needs openpilot's Python (cereal/capnp); SSH sessions start with the system one and without PYTHONPATH.
OP_DIR="${OP_DIR:-/data/openpilot}"
export PYTHONPATH="$OP_DIR${PYTHONPATH:+:$PYTHONPATH}"
PY=/usr/local/venv/bin/python
[ -x "$PY" ] || PY=python3
cd "$OP_DIR" || exit 1
exec nice -n 19 "$PY" -m openpilot.sunnypilot.diag.watch "$@"
