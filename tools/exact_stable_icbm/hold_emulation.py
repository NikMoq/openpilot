"""ARM emulation of the built prototype: short presses unchanged, held UP/DOWN presses by time.

Runs the exact original image plus the ICBM module (raw_image.py, unicorn) with synthetic GRA frames at the
periods seen on the road: 30 ms (Caddy Maxi wheel buttons) and 20 ms (short Caddy ACC stalk). Every queued
frame is acknowledged as transmitted. No ECU model: this checks only what the Panda puts on the bus.
Usage: python hold_emulation.py <prototype-manifest.json>
"""
import json
import struct
import sys

from raw_image import PrototypeImage, control, native, status

IDLE, ACCEPTED, WAIT_RELEASE, COMPLETE, REJECTED, ABORTED_PENDING_RELEASE, ABORTED, ABORTED_NO_PRESS = range(8)
UP_BIT, DOWN_BIT, SET_BIT = 1 << 11, 1 << 10, 1 << 16


class Bench:
  def __init__(self, manifest):
    self.image = PrototypeImage(manifest)
    self.t_us = 1000
    self.counter = 0
    self.request_id = 0
    self.image.write32(0x40000024, self.t_us)
    self.image.rx(0x288, 0, bytes.fromhex('0000400000000000'))
    self.image.rx(0x1A0, 0, bytes.fromhex('0000020000000000'))
    for _ in range(3):
      self.frame(20000)

  def frame(self, period_us, driver_bits=0):
    """One native GRA frame from the stalk; returns the button bits of what went to the radar."""
    self.t_us += period_us
    self.image.write32(0x40000024, self.t_us)
    queued, _ = self.image.rx(0x38A, 0, native(self.counter, driver_bits))
    self.counter = (self.counter + 1) & 15
    sent = 0
    for p in queued['2']:
      if struct.unpack_from('<I', p, 1)[0] >> 3 == 0x38A:
        sent |= int.from_bytes(p[6:10], 'little') & ((31 << 9) | (3 << 16))
      self.image.ack_return(p, 2)
    return sent

  def press(self, button, hold_ten_ms=0):
    self.request_id += 1
    control(self.image, 0xA9, self.request_id, button | (hold_ten_ms << 8))
    return status(self.image)

  def run(self, period_us, frames, driver_at=None, driver_bits=0):
    pressed = []
    for i in range(frames):
      bits = driver_bits if driver_at is not None and i >= driver_at else 0
      pressed.append(self.frame(period_us, bits))
    return pressed


def held_frames(sent, bit):
  return sum(1 for s in sent if s == bit)


def main(manifest):
  report = {}
  b = Bench(manifest)
  assert status(b.image)[0] == 2, status(b.image)                  # status version 2: holds known

  # Ordinary short press: 7 frames and COMPLETE at both periods (before: 6 frames and a timeout at 30 ms).
  for period in (20000, 30000):
    st = b.press(3)
    assert st[1] == ACCEPTED, st
    sent = b.run(period, 12)
    assert held_frames(sent, SET_BIT) == 7 and status(b.image)[1] == COMPLETE, (period, sent, status(b.image))
    report[f'short_set_frames_{period // 1000}ms'] = held_frames(sent, SET_BIT)

  for period, name in ((30000, 'maxi_30ms'), (20000, 'stalk_20ms')):
    for button, bit in ((1, UP_BIT), (2, DOWN_BIT)):
      st = b.press(button, 70)
      assert st[1] == ACCEPTED and st[2] == button, st
      sent = b.run(period, 50)
      n = held_frames(sent, bit)
      first = sent.index(bit)
      last = len(sent) - 1 - sent[::-1].index(bit)
      assert all(s == bit for s in sent[first:last + 1]), sent    # one continuous press
      assert all(s == 0 for s in sent[last + 1:]), sent             # then released, nothing more
      held_ms = n * period / 1000
      assert 660 <= held_ms <= 730, (name, button, n, held_ms)
      assert status(b.image)[1] == COMPLETE, status(b.image)
      report[f'hold_{"up" if button == 1 else "down"}_{name}'] = {'frames': n, 'held_ms': held_ms}

  before = status(b.image)
  for button, hold in ((3, 70), (4, 70), (1, 151), (5, 0)):        # SET/RES cannot be held; >1.5 s; bad button
    control(b.image, 0xA9, b.request_id + 1, button | (hold << 8))
    assert status(b.image) == before, (button, hold, status(b.image))
    assert held_frames(b.run(30000, 3), UP_BIT) == 0
  report['rejected_unchanged'] = True

  st = b.press(1, 150)                                             # the longest hold: 1.5 s
  sent = b.run(30000, 70)
  assert 1470 <= held_frames(sent, UP_BIT) * 30 <= 1530 and status(b.image)[1] == COMPLETE, status(b.image)

  st = b.press(1, 70)                                              # driver presses DOWN during the hold
  sent = b.run(30000, 30, driver_at=8, driver_bits=DOWN_BIT)
  assert held_frames(sent, UP_BIT) == 8 and all(s == DOWN_BIT for s in sent[8:]), sent
  assert status(b.image)[1] in (ABORTED_PENDING_RELEASE, ABORTED), status(b.image)
  b.run(30000, 3)                                                  # driver lets go
  assert status(b.image)[1] in (ABORTED, ABORTED_NO_PRESS) or status(b.image)[1] == ABORTED_PENDING_RELEASE
  report['driver_override'] = {'up_frames_before_driver': 8, 'state': status(b.image)[1]}

  b.run(30000, 3)
  st = b.press(2, 70)                                              # brake during the hold
  assert st[1] == ACCEPTED, st
  sent = b.run(30000, 5)
  b.image.rx(0x1A0, 0, bytes.fromhex('0000020000000000'))
  b.image.cpu.mem_write(b.image.symbols['brake_pressed'], b'\x01')
  sent += b.run(30000, 10)
  assert held_frames(sent[5:], DOWN_BIT) == 0, sent
  assert status(b.image)[1] in (ABORTED_PENDING_RELEASE, ABORTED, ABORTED_NO_PRESS), status(b.image)
  report['brake_abort'] = {'state': status(b.image)[1]}
  print(json.dumps({'status': 'PASS', **report}, indent=2))


if __name__ == '__main__':
  main(sys.argv[1])
