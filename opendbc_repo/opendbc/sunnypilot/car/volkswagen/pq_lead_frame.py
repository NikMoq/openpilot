"""PQ "lead target" frame for the stock ACC radar (7N0907572C, short Caddy).

openpilot only reports what it sees ahead in its own lane; the radar stays in charge of gas and brake.
The radar accepts it only under an ID it already receives: 0x631 mLicht_2, of which it copies exactly 4 bytes
and reads two light bits. The Panda (pq1000_lead firmware) lets this frame out on bus 2 (the radar side of the
gateway cut) and no longer forwards the native 0x631 there, so the two light bits are copied from the native one.
Layout (4 bytes, 20 Hz, sent whenever openpilot runs, engaged or not):
  0.0-3  counter 0..15, +1 every frame
  0.4    lead present
  0.5    lead stationary (|vLead| < 0.5 m/s)
  0.6    openpilot ok: lead data valid and fresh (<= 200 ms)
  0.7    0
  1      dRel, 0.5 m, 0..127 m (0..254); 255 = farther
  2.0    copy of native 0x631 byte 2 bit 0
  2.1-4  probability, 0..15
  2.5-7  |yRel|, 0.25 m, 0..7 (7 = 1.75 m or more)
  3.0    copy of native 0x631 byte 3 bit 0
  3.1-7  sum: ((b0 + b1 + (b2 & 0xFE)) & 0x7F) << 1
No lead (or data not ok): present, stationary, dRel, probability and yRel are 0; counter, ok bit, copied bits and
sum as usual. Out of range values stop at the edge.
"""
from opendbc.car.can_definitions import CanData

PQ_LEAD_FRAME_ADDR: int | None = 0x631   # mLicht_2, agreed with the radar side; None: the frame is not sent
PQ_LEAD_FRAME_STEP = 5                    # 100 Hz controls loop / 5 = 20 Hz
LEAD_MAX_AGE_S = 0.2
STATIONARY_MPS = 0.5
D_REL_MAX_M = 127.0


def _clip(value: int, lo: int, hi: int) -> int:
  return lo if value < lo else hi if value > hi else value


def encode_lead_frame(counter: int, ok: bool, lead, light_bits: tuple[int, int] = (0, 0)) -> bytes:
  present = bool(ok and lead is not None and lead.status)
  b0 = (counter & 0x0F) | (0x40 if ok else 0)
  b1 = b2 = 0
  if present:
    b0 |= 0x10
    if abs(float(lead.vLead)) < STATIONARY_MPS:
      b0 |= 0x20
    d_rel = float(lead.dRel)
    b1 = 255 if d_rel > D_REL_MAX_M else _clip(round(d_rel / 0.5), 0, 254)
    prob = _clip(round(float(lead.modelProb) * 15), 0, 15)
    y_abs = _clip(round(abs(float(lead.yRel)) / 0.25), 0, 7)
    b2 = (prob << 1) | (y_abs << 5)
  b2 |= light_bits[0] & 1
  b3 = (((b0 + b1 + (b2 & 0xFE)) & 0x7F) << 1) | (light_bits[1] & 1)
  return bytes((b0, b1, b2, b3))


class PQLeadFrame:
  """Builds the frame every PQ_LEAD_FRAME_STEP controls frames; disabled while the ID is not set."""

  def __init__(self, addr: int | None, bus: int):
    if addr is not None and not 0 < addr < 0x800:
      raise ValueError("lead frame ID must be an 11-bit standard ID")
    self.addr = addr
    self.bus = bus
    self.counter = 0

  def update(self, frame: int, now_nanos: int, CC_SP, light_bits: tuple[int, int] = (0, 0)) -> list[CanData]:
    if self.addr is None or frame % PQ_LEAD_FRAME_STEP != 0:
      return []
    input_ns = getattr(CC_SP, "icbm_input_timestamp_ns", 0)
    fresh = type(input_ns) is int and input_ns > 0 and 0 <= now_nanos - input_ns <= LEAD_MAX_AGE_S * 1e9
    ok = bool(fresh and getattr(CC_SP, "leadValid", False))
    dat = encode_lead_frame(self.counter, ok, CC_SP.leadOne, light_bits)
    self.counter = (self.counter + 1) % 16
    return [CanData(self.addr, dat, self.bus)]
