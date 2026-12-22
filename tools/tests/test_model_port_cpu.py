"""openpilot 1.0 model port, end to end on CPU: compile the pickles the way the device does (tinygrad DEV=CPU
instead of QCOM), then run modeld and dmonitoringmodeld on synthetic frames and build their messages.

Slow (several minutes) and needs clang plus the 1.0 driving onnx, so it is opt-in:
  MODEL_PORT_ONNX_DIR=<dir with driving_supercombo.onnx> pytest tools/tests/test_model_port_cpu.py
Image: tools/model_port/Dockerfile (pq35-model-port:local).
"""
import os
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
ONNX_DIR = os.environ.get('MODEL_PORT_ONNX_DIR')
CAM_W, CAM_H = 1928, 1208

sys.path.insert(0, str(ROOT / "tinygrad_repo"))
sys.path.insert(0, str(ROOT))
if "openpilot" not in sys.modules:  # the openpilot -> . symlink is a plain file in a Windows checkout
  _ns = types.ModuleType("openpilot")
  _ns.__path__ = [str(ROOT)]
  sys.modules["openpilot"] = _ns

needs_onnx = pytest.mark.skipif(not ONNX_DIR, reason="set MODEL_PORT_ONNX_DIR to run the CPU model port check")


def _euler2rot(euler):
  """Rz(yaw) * Ry(pitch) * Rx(roll), as euler2rot in common/transformations/orientation.cc."""
  (sr, sp, sy), (cr, cp, cy) = np.sin(euler), np.cos(euler)
  return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                   [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                   [-sp, cp * sr, cp * cr]])


def _stub_msgq():
  """msgq, params and transformations are native modules built for the device; the model classes only need their names."""
  def stub(name):
    mod = types.ModuleType(name)
    mod.__getattr__ = lambda attr: type(attr, (), {})
    return mod
  if not getattr(sys.modules.get('msgq'), '__file__', None):
    pkg = stub('msgq')
    pkg.__path__ = []
    sys.modules['msgq'] = pkg
    for sub in ('ipc_pyx', 'visionipc'):
      sys.modules[f'msgq.{sub}'] = stub(f'msgq.{sub}')
  if 'openpilot.common.params_pyx' not in sys.modules:
    params = stub('openpilot.common.params_pyx')
    params.Params = type('Params', (), {'get_bool': lambda self, key: False, 'put_bool_nonblocking': lambda self, key, value: None})
    sys.modules['openpilot.common.params_pyx'] = params
  name = 'openpilot.common.transformations.transformations'
  if name not in sys.modules:
    sys.modules[name] = stub(name)
    sys.modules[name].euler2rot_single = _euler2rot


def _run(cmd, env, cwd):
  r = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True)
  assert r.returncode == 0, f"{' '.join(map(str, cmd))}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}"
  return r.stdout


@pytest.fixture(scope='module')
def pickles(tmp_path_factory):
  out = tmp_path_factory.mktemp('pkl')
  env = dict(os.environ, DEV='CPU', PYTHONPATH=f"{ROOT / 'tinygrad_repo'}:{ROOT}:{ROOT / 'opendbc_repo'}")
  tg = ROOT / 'tinygrad_repo'
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info
  stride, y_h, uv_h, size = get_nv12_info(CAM_W, CAM_H)
  frame = f'{CAM_W},{CAM_H},{stride},{y_h},{uv_h},{size}'
  drive_frame = f'{CAM_W},{CAM_H},{stride},{y_h},{uv_h},{stride * (y_h + uv_h)}'
  py = sys.executable
  _run([py, tg / 'examples/openpilot/compile_onnx.py', Path(ONNX_DIR) / 'driving_supercombo.onnx', out / 'driving.pkl',
        '--out-of-band', '--benchmark-runs', '1'], env, out)
  _run([py, tg / 'examples/openpilot/compile_warp.py', '--frame', drive_frame, '--warp-to', '512x256', '--layout', 'yuv420',
        '--frames', '2', '--output', out / 'driving_warp.pkl', '--benchmark-runs', '1'], env, out)
  _run([py, tg / 'examples/openpilot/compile_onnx.py', ROOT / 'selfdrive/modeld/models/dmonitoring_model.onnx', out / 'dm.pkl',
        '--out-of-band', '--benchmark-runs', '1'], env, out)
  _run([py, tg / 'examples/openpilot/compile_warp.py', '--frame', frame, '--warp-to', '1440x960', '--layout', 'luma', '--border-fill', '16',
        '--transform-device', 'NPY', '--output', out / 'dm_warp.pkl', '--benchmark-runs', '1'], env, out)
  return out


class FakeBuf:
  def __init__(self, data: np.ndarray, width=CAM_W, height=CAM_H):
    self.data, self.width, self.height = data, width, height


@needs_onnx
def test_modeld_runs_scarab_and_fills_messages(pickles):
  _stub_msgq()
  from cereal import log
  import cereal.messaging as messaging
  from openpilot.selfdrive.modeld import modeld
  from openpilot.selfdrive.modeld.fill_model_msg import fill_model_msg, fill_pose_msg, PublishState
  from openpilot.selfdrive.modeld.constants import ModelConstants
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

  model = modeld.ModelState(CAM_W, CAM_H, model_path=pickles / 'driving.pkl', warp_path=pickles / 'driving_warp.pkl')
  model.warmup()
  size = get_nv12_info(CAM_W, CAM_H)[3]
  rng = np.random.default_rng(1)
  publish_state = PublishState()
  prev_action = log.ModelDataV2.Action()
  for frame in range(3):
    buf = FakeBuf(rng.integers(0, 256, size, dtype=np.uint8))
    desire = np.zeros(ModelConstants.DESIRE_LEN, dtype=np.float32)
    inputs = {'desire_pulse': desire, 'traffic_convention': np.array([1., 0.], dtype=np.float32),
              'action_t': np.array([0.3, 0.6], dtype=np.float32)}
    out = model.run({'img': buf, 'big_img': buf}, {'img': np.eye(3, dtype=np.float32), 'big_img': np.eye(3, dtype=np.float32)}, inputs)
    for key in ('plan', 'lane_lines', 'road_edges', 'lead', 'lead_prob', 'meta', 'desire_state', 'pose', 'action'):
      assert key in out and np.isfinite(out[key]).all(), key
    action = modeld.get_action_from_model(out, prev_action, 0.3, 0.6, 20.0)
    assert np.isfinite(action.desiredCurvature) and np.isfinite(action.desiredAcceleration)
    prev_action = action

    mv2 = messaging.new_message('modelV2')
    dmd = messaging.new_message('drivingModelData')
    fill_model_msg(dmd, mv2, out, action, publish_state, frame, frame, frame, 0.0, 0, 0.03, True)
    assert len(mv2.modelV2.position.x) == ModelConstants.IDX_N
    assert len(mv2.modelV2.laneLines) == 4 and len(mv2.modelV2.leadsV3) == 3
    assert len(mv2.modelV2.meta.desireState) == ModelConstants.DESIRE_PRED_WIDTH
    pose = messaging.new_message('cameraOdometry')
    fill_pose_msg(pose, out, frame, 0, 0, True)
    assert len(pose.cameraOdometry.trans) == 3
    # the recurrent state must move: next frame's inputs are this frame's outputs
  assert any(np.abs(model.input_queues[k].numpy()).sum() > 0 for k in model.state_pairs)


@needs_onnx
def test_dmonitoringmodeld_fills_the_message(pickles):
  _stub_msgq()
  from openpilot.selfdrive.modeld import dmonitoringmodeld as dm
  from openpilot.system.camerad.cameras.nv12_info import get_nv12_info

  model = dm.ModelState(CAM_W, CAM_H, model_path=pickles / 'dm.pkl', warp_path=pickles / 'dm_warp.pkl')
  size = get_nv12_info(CAM_W, CAM_H)[3]
  outputs = []
  for seed in (2, 3):
    frame = np.random.default_rng(seed).integers(0, 256, size, dtype=np.uint8)
    output, _ = model.run(FakeBuf(frame), np.zeros(3, dtype=np.float32), np.eye(3, dtype=np.float32))
    assert np.isfinite(output).all() and np.abs(output).max() > 0
    outputs.append(output)
  assert not np.array_equal(*outputs), "the model ignores its input"
  parsed = dm.parse_model_output(dm.slice_outputs(outputs[0], model.output_slices)) | {'raw_pred': b''}
  msg = dm.get_driverstate_packet(parsed, 1, 0, 0.01, 0.01).driverStateV2
  for data in (msg.leftDriverData, msg.rightDriverData):
    assert len(data.faceOrientation) == 3 and len(data.faceOrientationStd) == 3
    assert len(data.facePosition) == 2 and len(data.facePositionStd) == 2
    for prob in (data.faceProb, data.phoneProb, data.sleepProb, data.sunglassesProb):
      assert 0 <= prob <= 1
  assert 0 <= msg.wheelOnRightProb <= 1


def test_driver_monitoring_logic():
  """selfdrive/monitoring/test_monitoring.py with the native modules stubbed, so it also runs in this image."""
  pytest.importorskip("setproctitle", reason="runs in the pq35-model-port image")
  _stub_msgq()
  from openpilot.selfdrive.monitoring import test_monitoring
  tests = [n for n in dir(test_monitoring.TestMonitoring) if n.startswith('test_')]
  assert len(tests) >= 11

  class FreshParams:  # upstream gives every test its own params
    def get(self, *_, **__):
      return None

    def get_bool(self, *_):
      return False

    def put(self, *_, **__):
      pass

  test_monitoring.DriverMonitoring.__init__.__globals__['Params'] = FreshParams
  for name in tests:
    getattr(test_monitoring.TestMonitoring(), name)()
  test_monitoring.TestRunStepEngagement().test_run_step_engagement()
