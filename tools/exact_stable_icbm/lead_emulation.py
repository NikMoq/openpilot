"""ARM emulation of the lead target frame in the pq1000_lead image (sign_release.lead_tx).

Runs the real safety (can_send -> safety_tx_hook) and the real forwarding (can_rx -> fwd -> exact_icbm_forward)
of the built prototype before and after lead_tx:
  - openpilot's frame with the lead ID goes out only on bus 2 with 4 bytes;
  - the native frame with that ID is held back bus 0 -> 2 only while openpilot's is fresh (150 ms), otherwise it passes;
  - the native frame arriving on bus 2 does not raise a relay malfunction.
Usage: python lead_emulation.py <prototype-manifest.json> <lead frame ID>
"""
import hashlib
import json
import pathlib
import sys

from raw_image import RawExactImage, native
from sign_release import lead_tx, long_lead_tx

FRAME = bytes.fromhex("51190081")
NATIVE = bytes.fromhex("00000001")
OTHER = 0x5A0   # a native bus 0 frame seen on the road; must still reach the radar side


def sent(image, address, bus, raw):
  q, _ = image.host_tx(address, bus, raw)
  return sum(len(v) for v in q.values())


def forwarded(image, address, bus, raw):
  q, _ = image.rx(address, bus, raw)
  dest = 2 if bus == 0 else 0
  return sum(1 for p in q[str(dest)] if int.from_bytes(p[1:5], "little") >> 3 == address)


def fresh_window(path, lead_id):
  """The native frame against the age of openpilot's one, on a fresh image each time."""
  def run(steps, mode=(21, 0)):
    image = RawExactImage(path, hashlib.sha256(path.read_bytes()).hexdigest())
    image.clock(0, 0)
    image.call("set_safety_hooks", *mode)
    result, now = [], 0
    for wait_us, what in steps:
      now += wait_us
      image.clock(now * 1000, 0)
      if what == "native":
        q, _ = image.rx(lead_id, 0, NATIVE)
        out = [p[6:10] for p in q["2"]]
        assert out in ([], [NATIVE]), out
        result.append(len(out))
      elif what == "long":
        image.host_tx(lead_id, 2, FRAME + bytes(4))
      elif what == "bus0":
        image.host_tx(lead_id, 0, FRAME)
      else:
        assert sent(image, lead_id, 2, FRAME) == 1
    return result
  steady = [(50000, "op"), (25000, "native")] * 40
  return {
    "lead: openpilot silent, native passes": run([(20000, "native")] * 5) == [1] * 5,
    "lead: openpilot at 20 Hz, native held": run(steady) == [0] * 40,
    "lead: native held at 149 ms, back after 151 ms": run([(1000, "op"), (149000, "native"), (2000, "native")]) == [0, 1],
    "lead: openpilot back, native held again": run([(1000, "op"), (200000, "native"), (1000, "op"), (1000, "native")]) == [1, 0],
    "lead: refused host frames do not hold the native one": run([(1000, "long"), (1000, "native"), (1000, "bus0"), (1000, "native")]) == [1, 1],
    "lead: same with openpilot longitudinal": run([(1000, "native"), (1000, "op"), (1000, "native"), (151000, "native")], (21, 1)) == [1, 0, 1],
  }


def main(manifest_path, lead_id):
  manifest_path = pathlib.Path(manifest_path)
  manifest = json.loads(manifest_path.read_text())
  raw = (manifest_path.parent / manifest["prototypeFile"]).read_bytes()
  lead_id = int(lead_id, 0)
  patched = lead_tx(raw, lead_id)
  out = manifest_path.parent / "lead.unsigned.bin"
  out.write_bytes(patched)
  both = manifest_path.parent / "lead_long.unsigned.bin"
  both.write_bytes(long_lead_tx(patched, lead_id))
  stock = RawExactImage(manifest_path.parent / manifest["prototypeFile"], manifest["prototypeSha256"])
  lead = RawExactImage(out, hashlib.sha256(patched).hexdigest())
  free = 0x7F0
  relay = stock.symbols["relay_malfunction"]
  results = {
    "stock: lead ID bus 2 dropped": sent(stock, lead_id, 2, FRAME) == 0,
    "stock: native lead ID forwarded 0 -> 2": forwarded(stock, lead_id, 0, NATIVE) == 1,
    "lead: lead ID bus 2, 4 bytes sent": sent(lead, lead_id, 2, FRAME) == 1,
    "lead: lead ID bus 0 dropped": sent(lead, lead_id, 0, FRAME) == 0,
    "lead: lead ID 8 bytes dropped": sent(lead, lead_id, 2, FRAME + bytes(4)) == 0,
    "lead: other ID dropped": sent(lead, free, 2, FRAME) == 0,
    "lead: GRA_Neu bus 2 still sent": sent(lead, 0x38A, 2, bytes(4)) == sent(stock, 0x38A, 2, bytes(4)) == 1,
    "lead: ACC_System still dropped": sent(lead, 0x368, 2, FRAME + bytes(4)) == 0,
    **fresh_window(both, lead_id),
    "lead: other native traffic forwarded 0 -> 2": forwarded(lead, OTHER, 0, bytes(8)) == forwarded(stock, OTHER, 0, bytes(8)) == 1,
    "lead: native GRA_Neu still forwarded 0 -> 2": forwarded(lead, 0x38A, 0, native(0)) == 1,
    "lead: native lead ID on bus 2, no relay malfunction":
      (forwarded(lead, lead_id, 2, NATIVE), lead.read(relay, 1))[1] == b"\x00",
  }
  for name, ok in results.items():
    print(("PASS " if ok else "FAIL ") + name)
  if not all(results.values()):
    sys.exit(1)
  print(json.dumps({"lead_frame_id": hex(lead_id), "unsigned_sha256": hashlib.sha256(patched).hexdigest(),
                    "bytes": len(patched)}))


if __name__ == "__main__":
  main(*sys.argv[1:3])
