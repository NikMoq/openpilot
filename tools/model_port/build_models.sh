#!/usr/bin/env sh
# Compile the model pickles for the comma GPU (DEV=QCOM). Runs on the device, offroad, from the repo root:
#   sh tools/model_port/build_models.sh <dir with driving_supercombo.onnx> <output dir>
# Same tinygrad flags as openpilot 1.0 (openpilot/selfdrive/modeld/SConscript). The output pickles go to
# selfdrive/modeld/models/ in git, as the device runs a prebuilt tree and does not compile at start.
# The driving onnx is not kept in git (70 MB): openpilot 1.0 commit 5df3948, LFS oid
# 586696c9557db8523c1bf47d21e6dcb6bfd7a6076eab39e550dbaa21cf80840c (huggingface.co/buckets/commaai/openpilot-lfs).
set -e
SRC=${1:?onnx dir}
OUT=${2:?output dir}
ROOT=$(pwd)
PY=${PY:-/usr/local/venv/bin/python}
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd); SRC=$(cd "$SRC" && pwd)

# camera frame geometry, as camerad allocates it (system/camerad/cameras/nv12_info.py)
FRAME=$($PY -c "import sys; sys.path.insert(0, '$ROOT'); from system.camerad.cameras.nv12_info import get_nv12_info as g; s,y,u,n=g(1928,1208); print(f'1928,1208,{s},{y},{u},{n}')")
STRIDE=$(echo "$FRAME" | cut -d, -f3); YH=$(echo "$FRAME" | cut -d, -f4); UVH=$(echo "$FRAME" | cut -d, -f5)
# the driving warp reads the copied y+uv planes only (modeld copies stride*(y_height+uv_height) bytes)
DRIVE_FRAME="1928,1208,$STRIDE,$YH,$UVH,$((STRIDE * (YH + UVH)))"

export DEV=QCOM IMAGE=1 FLOAT16=1 NOLOCALS=1 JIT_BATCH_SIZE=0 OPENPILOT_HACKS=1
export PYTHONPATH="$ROOT/tinygrad_repo:$ROOT"
cd "$OUT"  # out-of-band pickles spool their buffers to a temp file in the current dir

echo "== driving model"
$PY "$ROOT/tinygrad_repo/examples/openpilot/compile_onnx.py" "$SRC/driving_supercombo.onnx" "$OUT/driving_tinygrad.pkl" --out-of-band --benchmark-runs 20
echo "== driving warp $DRIVE_FRAME"
$PY "$ROOT/tinygrad_repo/examples/openpilot/compile_warp.py" --frame "$DRIVE_FRAME" --warp-to 512x256 --layout yuv420 --frames 2 --output "$OUT/driving_warp_1928x1208_tinygrad.pkl"
echo "== driver monitoring model"
$PY "$ROOT/tinygrad_repo/examples/openpilot/compile_onnx.py" "$ROOT/selfdrive/modeld/models/dmonitoring_model.onnx" "$OUT/dmonitoring_model_tinygrad.pkl" --out-of-band --benchmark-runs 20
echo "== driver monitoring warp $FRAME"
$PY "$ROOT/tinygrad_repo/examples/openpilot/compile_warp.py" --frame "$FRAME" --warp-to 1440x960 --layout luma --border-fill 16 --transform-device NPY --output "$OUT/dm_warp_1928x1208_tinygrad.pkl"
# The checks inside compile_*.py only prove the result is repeatable, not that it is right: always compare the
# outputs with a CPU run as well (the 0.10.1 driver model returned plausible but wrong numbers on this GPU).
sha256sum "$OUT"/*.pkl
