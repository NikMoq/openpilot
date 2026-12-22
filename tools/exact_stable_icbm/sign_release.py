"""Frame and sign a built ICBM prototype with the public Panda debug key (the deployed bootstub accepts it).

Two variants from one prototype:
  stock   - the plain ICBM image (Caddy Maxi, 3 Nm rack, HCA limit 300);
  pq1000  - the same with the 10 Nm HCA pairing of the short Caddy: VW PQ limits object at 0x8B1C,
            max_torque 300->1000, max_rate_down 10->33, driver_torque_multiplier 3->10 (nothing else),
            exactly as EPS PQ35 tools/build_icbm_panda_m1000.py did for the shipped 0378b9a4 image.
  pq1000_lead - only with a lead frame ID: pq1000 plus that ID (bus 2, 4 bytes) in the VW PQ stock TX list,
            and the native frame with that ID not forwarded from bus 0 to bus 2,
            for the lead target frame to the stock ACC radar (see lead_tx).
Framing is panda crypto/sign.py with SETLEN: append b"VERS" + version 2, length word at offset 0,
RSA PKCS#1 v1.5 over SHA-1 of payload[4:]. The key never leaves this process.
Usage: python sign_release.py <prototype.unsigned.bin> <debug key> <debug.pub> <out dir> [lead frame ID]
"""
import hashlib
import json
import struct
import sys
from pathlib import Path

from Crypto.PublicKey import RSA

PUB_DER_SHA = "7b96375770f70167da174aec1908415d59ff8b6c9b79c87d50423c11682be304"
OBJ = 0x8B1C
STOCK_OBJECT = bytes.fromhex("2c010000" + "00" * 28 + "06000000" "0a000000" "71000000" "01000000" "50000000" "03000000")
PQ1000 = {"max_torque": (0, 300, 1000), "max_rate_down": (36, 10, 33), "driver_torque_multiplier": (52, 3, 10)}


def sha(data):
  return hashlib.sha256(data).hexdigest()


def encode(payload):
  return b"\x00\x01" + b"\xff" * 0x69 + b"\x00" + hashlib.sha1(payload[4:]).digest()


def verify(signed, pub):
  length = struct.unpack_from("<I", signed, 0)[0]
  if length + 128 != len(signed):
    return False
  decoded = pow(int.from_bytes(signed[length:], "big"), pub.e, pub.n).to_bytes(128, "big")
  return decoded == encode(signed[:length])


def frame(raw):
  dat = raw + b"VERS" + struct.pack("<I", 2)
  return struct.pack("<I", len(dat)) + dat[4:]


def pq1000(payload):
  out = bytearray(payload)
  assert out[OBJ:OBJ + len(STOCK_OBJECT)] == STOCK_OBJECT, "VW PQ limits object mismatch"
  for off, old, new in PQ1000.values():
    assert struct.unpack_from("<i", out, OBJ + off)[0] == old
    struct.pack_into("<i", out, OBJ + off, new)
  changed = [i for i in range(len(out)) if out[i] != payload[i]]
  assert changed == [OBJ, OBJ + 1, OBJ + 36, OBJ + 52], [hex(i) for i in changed]
  return bytes(out)


BASE = 0x08004000
FLASH_END = 0x080191A0
# VW PQ stock safety config (const): rx_checks, 6 rx checks, tx_msgs -> 0x0800D144, 4 tx entries.
PQ_STOCK_CFG = 0x8890
PQ_STOCK_CFG_BYTES = bytes.fromhex("d4250020 06000000 44d10008 04000000")
# Its CanMsg table {addr, bus, len, check_relay}: HCA_1/0/5/relay, LDW_1/0/8/relay, GRA_Neu/0/4, GRA_Neu/2/4.
PQ_STOCK_TX = 0x9144
LEAD_BLOCK_MAGIC = 0x4B42444C   # "LDBK" in exact_icbm.c
LEAD_LEN = 4                   # the radar copies exactly 4 bytes of 0x631
PQ_STOCK_TX_BYTES = bytes.fromhex("d2000000 00000000 05000000 01000000 be050000 00000000 08000000 01000000 "
                                  + "8a030000 00000000 04000000 00000000 8a030000 02000000 04000000 00000000")


def lead_tx(raw, lead_id):
  """Lead target frame to the radar: VW PQ stock safety lets it out on bus 2, and the native one is not forwarded.

  The radar only accepts the frame under an ID it already receives (0x631 mLicht_2, 4 bytes), so:
  - TX: the original 4-entry table cannot grow in place; a copy with a fifth entry {ID, bus 2, 4 bytes, no relay
    check} goes after the image and the stock config points at it with length 5. No relay check on purpose: the
    native frame shows up on bus 2 while the relay is closed, which must not count as a relay malfunction.
  - Forwarding: the module's "LDBK" marker gets the ID, so exact_icbm_forward drops the native frame bus 0 -> 2.
  Everything else, the long-control config included, is unchanged.
  """
  if not 0 < lead_id < 0x800 or lead_id in (0x0D2, 0x5BE, 0x38A, 0x368, 0x56A):
    raise ValueError("lead frame ID must be an 11-bit ID that openpilot does not already send")
  out = bytearray(raw)
  assert out[PQ_STOCK_CFG:PQ_STOCK_CFG + 16] == PQ_STOCK_CFG_BYTES, "VW PQ stock config mismatch"
  assert out[PQ_STOCK_TX:PQ_STOCK_TX + 64] == PQ_STOCK_TX_BYTES, "VW PQ stock TX table mismatch"
  marker = struct.pack("<II", LEAD_BLOCK_MAGIC, 0)
  at = out.find(marker)
  assert at > 0 and at % 4 == 0 and out.find(marker, at + 1) == -1, "lead block marker"
  struct.pack_into("<I", out, at + 4, lead_id)
  out.extend(bytes(-len(out) % 4))
  table = len(out)
  out.extend(PQ_STOCK_TX_BYTES + struct.pack("<iiiI", lead_id, 2, LEAD_LEN, 0))
  assert BASE + len(out) <= FLASH_END, "image budget"
  struct.pack_into("<II", out, PQ_STOCK_CFG + 8, BASE + table, 5)
  changed = [i for i in range(len(raw)) if out[i] != raw[i]]
  allowed = set(range(PQ_STOCK_CFG + 8, PQ_STOCK_CFG + 16)) | set(range(at + 4, at + 8))
  assert changed and set(changed) <= allowed, changed
  return bytes(out)




# VW PQ long safety config (const): the same rx checks, tx_msgs -> 0x0800D184, 4 tx entries.
PQ_LONG_CFG = 0x887C
PQ_LONG_CFG_BYTES = bytes.fromhex("d4250020 06000000 84d10008 04000000")
# Its table: HCA_1/0/5/relay, LDW_1/0/8/relay, ACC_System/0/8/relay, ACC_GRA_Anzeige/0/8/relay.
PQ_LONG_TX = 0x9184
PQ_LONG_TX_BYTES = bytes.fromhex("d2000000 00000000 05000000 01000000 be050000 00000000 08000000 01000000 "
                                 + "68030000 00000000 08000000 01000000 6a050000 00000000 08000000 01000000")


def long_lead_tx(payload, lead_id):
  """The lead target frame in openpilot longitudinal mode too (safety param 1).

  lead_tx stops the native frame in every mode but lets openpilot's one out only in the stock mode, so with
  openpilot longitudinal the radar would lose 0x631 altogether. Same approach: a copy of the long table with
  a fifth entry after the image, nothing else changes. Takes and returns an image without a signature.
  """
  out = bytearray(payload)
  assert out[PQ_LONG_CFG:PQ_LONG_CFG + 16] == PQ_LONG_CFG_BYTES, "VW PQ long config mismatch"
  assert out[PQ_LONG_TX:PQ_LONG_TX + 64] == PQ_LONG_TX_BYTES, "VW PQ long TX table mismatch"
  assert struct.unpack_from("<I", out, PQ_STOCK_CFG + 12)[0] == 5, "lead_tx must come first"
  out.extend(bytes(-len(out) % 4))
  table = len(out)
  out.extend(PQ_LONG_TX_BYTES + struct.pack("<iiiI", lead_id, 2, LEAD_LEN, 0))
  assert BASE + len(out) <= FLASH_END, "image budget"
  struct.pack_into("<II", out, PQ_LONG_CFG + 8, BASE + table, 5)
  return bytes(out)


def main(raw_path, key_path, pub_path, out_dir, lead_id=None):
  raw = Path(raw_path).read_bytes()
  key, pub = RSA.import_key(Path(key_path).read_bytes()), RSA.import_key(Path(pub_path).read_bytes())
  assert sha(pub.export_key("DER")) == PUB_DER_SHA, "not the Panda debug public key"
  out = Path(out_dir)
  out.mkdir(parents=True, exist_ok=True)
  manifest = {"raw_sha256": sha(raw), "raw_bytes": len(raw), "public_key_der_sha256": PUB_DER_SHA, "variants": {}}
  framed = frame(raw)
  variants = [("stock", framed), ("pq1000", pq1000(framed))]
  if lead_id is not None:
    variants.append(("pq1000_lead", pq1000(frame(lead_tx(raw, int(lead_id, 0))))))
    variants.append(("pq1000_lead_long", pq1000(frame(long_lead_tx(lead_tx(raw, int(lead_id, 0)), int(lead_id, 0))))))
    manifest["lead_frame_id"] = hex(int(lead_id, 0))
  for name, payload in variants:
    signature = pow(int.from_bytes(encode(payload), "big"), key.d, key.n).to_bytes(128, "big")
    signed = payload + signature
    assert verify(signed, pub)
    for tamper in (4, len(payload) - 8, len(payload) + 5):   # application, version tag, signature
      bad = bytearray(signed)
      bad[tamper] ^= 1
      assert not verify(bytes(bad), pub)
    (out / name).mkdir(exist_ok=True)
    (out / name / "panda.bin.signed").write_bytes(signed)
    manifest["variants"][name] = {"framed_payload_sha256": sha(payload), "signed_sha256": sha(signed),
                                  "length": len(payload), "signature_hex": signature.hex()}
  (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
  print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
  main(*sys.argv[1:6])
