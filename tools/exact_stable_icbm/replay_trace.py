"""Real recorded traffic through the image: every frame must come out on the other side once, in order, byte for byte.
python replay_trace.py <image> <frames.bin (t us, bus, id, dlc, data)> <param> [op: also send openpilot's 0x631 at 20 Hz]"""
import hashlib, pathlib, sys
from collections import Counter
import struct
from raw_image import RawExactImage
p, z, param, op = pathlib.Path(sys.argv[1]), list(struct.iter_unpack("<QBHB8s", pathlib.Path(sys.argv[2]).read_bytes())), int(sys.argv[3]), 'op' in sys.argv[4:]
img = RawExactImage(p, hashlib.sha256(p.read_bytes()).hexdigest())
img.clock(0, 0); img.call('set_safety_hooks', 21, param)
t = [r[0] for r in z]
bad, n, last_op, states = Counter(), Counter(), 0, Counter()
def out(q): return [((x[1] | x[2] << 8 | x[3] << 16 | x[4] << 24) >> 3, x[6:6 + (x[0] >> 4)]) for x in q]
for k in range(len(t)):
  now, b, a, d = z[k][0], z[k][1], z[k][2], z[k][4][:z[k][3]]
  img.clock(now * 1000, 0)
  if op and now - last_op >= 50000:
    last_op = now; q, _ = img.host_tx(0x631, 2, bytes.fromhex('51190081'))
    n['openpilot 0x631 on bus 2'] += len(q['2'])
  q, _ = img.rx(a, b, d)
  got = out(q[str(2 - b)]); extra = sum(len(q[x]) for x in q if x != str(2 - b))
  n['bus%d->%d' % (b, 2 - b)] += 1
  if got != [(a, d)] or extra: bad[(b, hex(a), 'dropped' if not got else 'changed')] += 1
  if k % 500 == 0: states[str({s: v for s, v in img.state().items() if v})] += 1
print(p.name, sys.argv[2].split('/')[-1], 'param', param, 'op' if op else '', '%.1f s' % ((t[-1] - t[0]) / 1e6), dict(n)); print('  not identical:', dict(bad) or 'none'); print('  relay', img.state()['relay_malfunction'], states.most_common(4))
