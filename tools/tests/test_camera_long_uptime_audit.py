"""Read-only lifecycle audit reproductions; no proposed release-on-timeout policy."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace as NS

spec = importlib.util.spec_from_file_location('camera_long_uptime_adapter', Path(__file__).resolve().parents[2] /
                                               'sunnypilot/selfdrive/controls/lib/camera_speed_adapter.py')
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def event(identity, *, state='ACTIVE', valid=True, passed=False, raw=60., reason='offline_approach'):
  return NS(speedCameraControlVersion=1, speedCameraControlEventId=identity,
            speedCameraControlState=state, speedCameraControlDistance=0. if passed else 100.,
            speedCameraControlSpeedLimit=raw / 3.6, speedCameraControlValid=valid,
            speedCameraControlAutoControlAllowed=True, speedCameraControlPassProven=passed,
            speedCameraControlReason=reason)


def update(adapter, data):
  return adapter.update(data, enabled=True, reliable=True, engaged=True, reaction_distance=300)


def test_expired_active_event_holds_old_ceiling_and_blocks_unrelated_events():
  adapter = module.CameraSpeedAdapter()
  assert update(adapter, event('old')).automatic
  expired = event('', state='IDLE', valid=False, reason='camera_source_expired')
  for _second in range(3601):
    held = update(adapter, expired)
    assert held.automatic and held.event_id == 'old' and not held.countdown_valid
  for candidate in [event('new', raw=40.), event('new', state='PASSED', valid=False, passed=True)]:
    held = update(adapter, candidate)
    assert held.event_id == 'old' and held.raw_limit == 60. / 3.6 and held.automatic


def test_same_identity_refresh_can_recover_then_explicit_pass_releases():
  adapter = module.CameraSpeedAdapter()
  update(adapter, event('old'))
  update(adapter, event('', state='IDLE', valid=False, reason='camera_source_expired'))
  recovered = update(adapter, event('old'))
  assert recovered.automatic and recovered.countdown_valid
  passed = update(adapter, event('old', state='PASSED', valid=False, passed=True))
  assert passed.state == 'PASSED' and not passed.automatic
  assert update(adapter, event('new', raw=40.)).event_id == 'new'


def test_two_hours_of_distinct_completed_episodes_have_no_uptime_cutoff():
  adapter = module.CameraSpeedAdapter()
  for simulated_seconds in range(0, 7200, 10):
    identity = f'encounter-{simulated_seconds}'
    active = update(adapter, event(identity))
    assert active.automatic and active.event_id == identity
    passed = update(adapter, event(identity, state='PASSED', valid=False, passed=True))
    assert passed.state == 'PASSED' and not passed.automatic
  # The adapter consumes no clock; this exercises 720 successive completed episodes.
  assert len(adapter._suppressed) == 720
