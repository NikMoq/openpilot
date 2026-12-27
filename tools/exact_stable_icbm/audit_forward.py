"""Every 11-bit ID, both directions, each safety mode, on the built image: passes unchanged / changed / dropped.
python audit_forward.py <unsigned image> <mode> <param>"""
import hashlib, pathlib, sys, struct
from raw_image import RawExactImage, native
p, mode, param = pathlib.Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
img = RawExactImage(p, hashlib.sha256(p.read_bytes()).hexdigest())
start = 0; now = [0]
def tick(us=700):
  now[0] += us; img.clock(now[0]*1000, start)
img.clock(0, start)
r = img.call('set_safety_hooks', mode, param)
print('set_safety_hooks ->', r)
SKIP = {int(x, 16) for x in sys.argv[4].split(',')} if len(sys.argv) > 4 else set()   # relay checks: they stop all forwarding
def one(addr, bus, raw):
  tick()
  q, _ = img.rx(addr, bus, raw)
  dst = '2' if bus == 0 else '0'
  others = [k for k in q if k != dst and q[k]]
  out = [(struct.unpack_from('<I', x, 1)[0] >> 3, x[6:6+(x[0] >> 4)]) for x in q[dst]]
  if others: return 'also to bus ' + ','.join(others)
  if not out: return 'DROPPED'
  if len(out) != 1 or out[0][0] != addr or out[0][1] != raw: return 'CHANGED %s->%s' % (raw.hex(), out[0][1].hex())
  return None
for bus in (0, 2):
  res = {}
  for addr in [a for a in range(0x800) if bus or a not in SKIP]:
    for raw in (bytes(8), b'\xff'*8) if addr != 0x38A else (native(addr & 15, 0), native((addr+1) & 15, 1 << 16)):
      x = one(addr, bus, raw)
      if x: res.setdefault(addr, []).append(x)
  for n in range(9):
    x = one(0x5A0, bus, bytes(range(n)))
    if x: res.setdefault('len%d' % n, []).append(x)
  for a in (0x17330000, 0x1BFEBA00, 0x1BFEBA01):
    x = one(a, bus, bytes(range(8)))
    if x: res.setdefault(hex(a), []).append(x)
  print('mode', mode, 'param', param, 'bus', bus, '->', 2 - bus, ': not transparent', len(res))
  for k, v in list(res.items())[:14]: print('   ', hex(k) if isinstance(k, int) else k, v)
print('relay_malfunction', img.state()['relay_malfunction'])
