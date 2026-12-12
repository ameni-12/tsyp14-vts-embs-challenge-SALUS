"""spoof: forge a stop request (0x0F0) with a guessed tag and a guessed permit. Needs no key."""

from __future__ import annotations

import can

from cabinguard.attacks.core import (
    Attacker,
    AttackOptions,
    AttackResult,
    decode_acks,
    forge_crc,
    judge,
    oracle_state,
    wire_freshness,
)
from cabinguard.protocol.ids import CanId, RequestType
from cabinguard.protocol.messages import MrmRequest
from cabinguard.protocol.secure_frame import FRAME_LEN, Sender


def spoof(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)
    att.drain()
    if opts.scenario:
        opts.scenario(False)  # best case for the attacker: a live nonce and a completed sequence
    seen = att.drain()
    nonces = [a["nonce"] for a in decode_acks(seen) if a["status"] == "NONCE_ISSUED"]
    legit = [f for f in seen if f.can_id == CanId.DMS_STATUS and len(f.data) == FRAME_LEN]
    trip_lo, counter = wire_freshness(legit[-1].data) if legit else (1, 0)
    base = oracle_state(opts)
    n = max(1, opts.count // 4)
    wrong_key = Sender(bytes(16), CanId.MRM_REQUEST, trip=max(1, trip_lo), counter=counter)
    stolen_tag = legit[-1].data[12:] if legit else bytes(8)
    for i in range(opts.count):
        kind = i // n % 4
        permit = nonces[-1] if nonces and i % 2 else att.rng.getrandbits(32)  # nonce used as permit
        payload = MrmRequest(RequestType.MRM_STOP, 20, True, permit).pack()
        if kind == 3:
            frame = wrong_key.seal(payload)
        else:
            body = payload + bytes([(counter + 1 + i) & 0xFF, trip_lo, ((counter + 1 + i) >> 8) & 0xFF])
            tag = (att.rng.randbytes(8), stolen_tag, bytes(8))[kind]
            frame = forge_crc(CanId.MRM_REQUEST, body) + tag
        att.send(CanId.MRM_REQUEST, frame)
        if i % 10 == 9:
            opts.sleep(0.01)
    acks = decode_acks(att.wait(opts.settle_s))
    ev = [f"{opts.count} forged 0x0F0 frames: random tag, stolen tag, zero tag, wrong-key tag"]
    return judge("spoof", att, acks, base=base, evidence=ev, check_lockout=True)
