"""Frame and sign a built ICBM prototype with the public Panda debug key (the deployed bootstub accepts it).

Two variants from one prototype:
  stock   - the plain ICBM image (Caddy Maxi, 3 Nm rack, HCA limit 300);
  pq1000  - the same with the 10 Nm HCA pairing of the short Caddy: VW PQ limits object at 0x8B1C,
            max_torque 300->1000, max_rate_down 10->33, driver_torque_multiplier 3->10 (nothing else),
            exactly as EPS PQ35 tools/build_icbm_panda_m1000.py did for the shipped 0378b9a4 image.
Framing is panda crypto/sign.py with SETLEN: append b"VERS" + version 2, length word at offset 0,
RSA PKCS#1 v1.5 over SHA-1 of payload[4:]. The key never leaves this process.
Usage: python sign_release.py <prototype.unsigned.bin> <debug key> <debug.pub> <out dir>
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


def main(raw_path, key_path, pub_path, out_dir):
  raw = Path(raw_path).read_bytes()
  key, pub = RSA.import_key(Path(key_path).read_bytes()), RSA.import_key(Path(pub_path).read_bytes())
  assert sha(pub.export_key("DER")) == PUB_DER_SHA, "not the Panda debug public key"
  out = Path(out_dir)
  out.mkdir(parents=True, exist_ok=True)
  manifest = {"raw_sha256": sha(raw), "raw_bytes": len(raw), "public_key_der_sha256": PUB_DER_SHA, "variants": {}}
  framed = frame(raw)
  for name, payload in (("stock", framed), ("pq1000", pq1000(framed))):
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
  main(*sys.argv[1:5])
