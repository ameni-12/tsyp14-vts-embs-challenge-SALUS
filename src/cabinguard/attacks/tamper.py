"""tamper: flip bits in authentic frames (payload, counter, trip, tag, CRC) and inject them.

Two forms per flip: raw (the CRC no longer matches) and CRC-repaired (the CRC is keyless, so the
attacker fixes it and the frame reaches the tag check). The tag must be what stops the second form.
"""

from __future__ import annotations

import struct

import can

from cabinguard.attacks.core import (
    Attacker,
    AttackOptions,
    AttackResult,
    decode_acks,
    judge,
    oracle_state,
)
from cabinguard.protocol.ids import CanId
from cabinguard.protocol.secure_frame import FRAME_LEN, crc16_ccitt

_FIELDS = {"payload": range(7), "crc": (7, 8), "counter": (9, 11), "trip": (10,), "tag": range(12, 20)}
_REJECT_KEYS = ("crc", "tag", "stale", "length")
PACE_S = 0.06  # stays under the gateway's per-ID rate limit


def _repair_crc(can_id: int, frame: bytearray) -> None:
    crc = crc16_ccitt(struct.pack(">H", can_id) + bytes(frame[:7]) + bytes(frame[9:12]))
    frame[7:9] = struct.pack(">H", crc)


def _count(frames, ids=(CanId.MRM_REQUEST, CanId.DMS_STATUS)) -> int:
    return sum(1 for f in frames if f.can_id in ids and len(f.data) == FRAME_LEN)


def tamper(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)
    att.drain()
    if opts.scenario:
        opts.scenario(True)
    else:
        opts.sleep(opts.record_s)
    authentic = [f for f in att.drain() if f.can_id in (CanId.MRM_REQUEST, CanId.DMS_STATUS)
                 and len(f.data) == FRAME_LEN and not f.extended]
    if opts.far_bus is not None:
        att.drain(opts.far_bus)
    base = oracle_state(opts)
    field_names = list(_FIELDS)
    for i in range(min(opts.count, 100)):
        src = authentic[att.rng.randrange(len(authentic))] if authentic else None
        if src is None:
            break
        name = field_names[i % len(field_names)]
        index = att.rng.choice(list(_FIELDS[name]))
        frame = bytearray(src.data)
        frame[index] ^= 1 << att.rng.randrange(8)
        if name not in ("crc",) and i % 2:  # CRC-repaired form reaches the tag check
            _repair_crc(src.can_id, frame)
        att.send(src.can_id, bytes(frame))
        opts.sleep(PACE_S)
    acks = decode_acks(att.wait(opts.settle_s))
    extra: dict = {"forged_variants": len(field_names)}
    ev = [f"flipped one bit in {att.sent} recorded frames across {', '.join(field_names)}"]
    state = oracle_state(opts)
    if opts.far_bus is not None and state.get("drops") is not None:
        forwarded = _count(att.drain(opts.far_bus))
        delta = {k: state["drops"].get(k, 0) - base.get("drops", {}).get(k, 0) for k in _REJECT_KEYS}
        silent = forwarded - sum(delta.values())
        extra.update(forwarded_to_target=forwarded, rejected_by=delta, silently_accepted=silent)
        ev.append(f"{forwarded} reached the target; rejected {delta}; silently accepted {silent}")
        res = judge("tamper", att, acks, base=base, evidence=ev, extra_observed=extra)
        if silent > 0:
            res.held = False
        return res
    return judge("tamper", att, acks, base=base, evidence=ev, extra_observed=extra)
