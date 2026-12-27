# ICBM addition to exact original stable Panda

Only the exact original signed firmware is an admitted base:
`ef8ea87c17f0802bec38f754d93a3fb2c9850c640b5ba95e01e661323545daba`.
It is the firmware blob in stable commit
`3b9179406c4a43319af3383157fc83e1098cba4d`. No firmware source-tree
substitution or alternate Panda base exists in this workflow.

The builder changes only two previously unhandled A9/AA USB table entries
and three reviewed callsites: native GRA forwarding, TXOK checksum/observation,
and reset-to-main extension initialization. All other original application
bytes remain identical, including DF/F3, MADS, HCA, safety, data initialization,
original RAM/stack/queue locations and the original version tag. The exact
before/after allowlist is generated in `prototype-manifest.json`.

The appended integer-only module occupies its own state at `0x20040000`.
The module preserves the native RX packet and does not call or replace original
RX validation. Independent stricter ICBM eligibility observes original prior
RX status and checks current checksum/counter/freshness. Synthetic button
frames pass through original `can_send` with TX enforcement enabled. Driver
frames retain ordinary forwarding. COMPLETE requires matching original TXOK
return evidence; it is not a radar application acknowledgement.

## Reproduce unsigned prototype

Tested compiler: ARM bare-metal GCC9.2.1. Install Python dependencies from
`requirements.txt` in an isolated environment. Supply a new output directory:

```sh
OUT=/tmp/exact-icbm-build sh tools/exact_stable_icbm/build.sh
python tools/exact_stable_icbm/build_prototype.py \
  --repo /path/to/openpilot \
  --module-elf /tmp/exact-icbm-build/module.elf \
  --output /tmp/exact-icbm-prototype
```

`--repo` extracts only the pinned stable Git firmware blob and verifies its
SHA-256. Alternatively use `--original /path/to/exact-stable.bin.signed`.
The input is never modified. The output is explicitly unsigned and retains
the old length word until separate authorized framing/signing. It is not an
installable firmware. No signing key, device connection or upload is used.

ICBM v1 (module 2508 bytes, 64 bytes of state) gave prototype SHA-256
`0523b0181b8f1b5be29fd688a7207ee8690ed2dd64973dcc747f942427e06695`
(60060 bytes); GCC 9.2.1 from Ubuntu 20.04 (`gcc-arm-none-eabi`) reproduces it
byte for byte, and `sign_release.py` reproduces both shipped signed images
(9c86febc stock, 0378b9a4 PQ1000).

ICBM v2 (21.12.2026): module 2568 bytes, 68 bytes of state, prototype 60120
bytes, SHA-256 `8666ff8bd0644d49c83cd78eb6071ac4b6d5195984491a4b07e42cae9b1ee768`.
- Status version 2. The A9 request keeps id in wValue and the button (1..4) in
  the low byte of wIndex; the high byte is a hold time in 10 ms for UP/DOWN only
  (0 = ordinary short press, at most 150 = 1.5 s). A held press lasts by time,
  not frames: GRA periods differ (20 ms ACC stalk, 30 ms wheel buttons). It ends
  with the ordinary release; driver, pedal and guard checks are unchanged.
- The short press timeout is 300 ms (was 200 ms): at the 30 ms GRA period of
  the Caddy Maxi the 7th frame came after 200 ms, so every press ended ABORTED.
GCC input source/path differences may change ELF metadata; the module BIN
and complete prototype body are the reproducibility targets.

## Radar view with openpilot longitudinal

With safety param 1 the stock radar must stay in ACC standby. Before this it heard SET, engaged by itself, dropped
out, and 0.43 s after openpilot's engagement took "engine cruise active in standby" for a fault (22.12.2026).
In the frames forwarded bus 0 -> 2 the module now clears the SET/RES/+/- buttons (0x38A), MO2_Sta_GRA 1/2 (0x288),
BR8_Sta_ACC_Anf and BR8_StaBrSyst (0x1AC, not while the radar's AWV requests braking) and sets Motor_3 bit 37 (0x380).
In 23 recordings of the stock ACC these four status bits are the ones that separate ACC from ordinary driving
and from braking by the driver. Param 0 and the car bus are unchanged. `long_radar_emulation.py <image>` checks it.
Prototype 60552 bytes, SHA-256 `b4b295dd8df1f585d4554bf16e0bd0c10e4b01cfa15d5b73c14120e7d41c76de`.

## The radar's own ACC next to openpilot (safety param 3, trial)

A fourth callsite, `safety_rx_hook` in `can_rx` (0x0800AE36), lets the module read the radar's status (0x368 on bus 2,
which is never forwarded) and the engine's; the original hook runs unchanged after it. The radar hears the buttons.
While it is active it sees the real engine and brakes, while it is in standby the param 1 view above. In the 22.12
recording it left after 0.42 s only because the engine did not confirm; the fault came later, from the engine
reporting an active cruise to a radar in standby. On the gas it is shown "overridden", and after a stop (it leaves
after 3 s) RES is pressed for it on bus 2 once the car drives. Its ACC frames still never reach the car.
`active_radar_emulation.py <image>` checks it. Params 0 and 1: 63000 recorded frames forwarded exactly as before.
Prototype 61208 bytes, SHA-256 `fa220a724bb5d8267472e4525ad5d1a62e5875c953c31fae3a86fa6e7ed3d66a`.
On comma: `touch /data/radar_active` and a restart; without the file nothing changes.

## Signing and emulation

`sign_release.py <prototype.unsigned.bin> <debug key> <debug.pub> <out>` frames
(SETLEN, VERS 2) and signs with the public Panda debug key, writing `stock`
(Caddy Maxi) and `pq1000` (short Caddy: 10 Nm HCA limits) variants.
`hold_emulation.py <prototype-manifest.json>` runs the built image in the ARM
emulator below: short presses, held UP/DOWN at 20 and 30 ms, rejected requests,
driver and brake aborts.

## Raw ARM testing API

`raw_image.py` loads supplied bytes, verifies their expected hash before Reset,
then runs original startup and original RX/TX/safety/forwarding/queue functions.
It never loads a source-rebuilt replacement firmware. `original_abi.json`
records the independently evidenced exact-image addresses.

```python
from raw_image import PrototypeImage, control, status, native
image = PrototypeImage('/tmp/exact-icbm-prototype/prototype-manifest.json')
print(status(image))
```

The API exposes `rx(address,bus,payload)`, `tx(address,bus,payload)`,
`clock(event_ns,start_ns)` and `ack_return(queued_packet,target_bus)`.
`ack_return` models successful transmitter completion through actual original
`process_can`, not an ECU response. The caller supplies CAN, timing and
heartbeat/configuration inputs explicitly. No driver is created or vehicle
connection opened. Use `RawExactImage(path,expected_sha256)` for exact-original
comparisons.

Original hardware initialization, LEDs and physical transmitter drain are
fixtures. Software equivalence, synthetic ACC models and CAN replay do not
prove physical EPS recovery or ICBM operation. Recordings and generated binaries
belong outside this source package. Physical validation remains separate.

## Lead target frame (pq1000_lead, short Caddy with stock ACC)

openpilot reports its lead to the stock ACC radar in a 4-byte frame under 0x631
(mLicht_2, an ID the radar already receives; it reads two light bits from it,
which openpilot copies from the native frame). `sign_release.py <..> 0x631`
adds the `pq1000_lead` variant: the VW PQ stock TX table (4 entries, 0x9144) is
copied after the image with a fifth entry {0x631, bus 2, 4 bytes, no relay
check} and the stock config (0x8890) points at it; the module's `LDBK` marker
gets 0x631, so `exact_icbm_forward` holds the native 0x631 back from bus 0 to bus 2
while openpilot's own is fresher than 150 ms (`exact_icbm_host_send` notes it); when
openpilot is silent the native frame passes. With the marker at 0 (all other variants) forwarding is unchanged.
`lead_emulation.py <prototype-manifest.json> 0x631` checks both on the real
safety and forwarding code.

## Brake at a standstill with the stock ACC (safety param 0)

The original safety ends openpilot on every brake press. On the move the engine drops the cruise too, so that stays.
At a standstill the engine and the radar keep the cruise active and drive off by themselves on release, therefore
`stand_brake_resume` allows controls again on that release: only if they were allowed when the press began and, all
through it, the car stood, `MO2_Sta_GRA` was 1/2 and the frames kept coming. selfdrived follows the Panda
(`sunnypilot/selfdrive/selfdrived/stock_acc_follow.py`). `stand_brake_emulation.py <image>` checks it.
