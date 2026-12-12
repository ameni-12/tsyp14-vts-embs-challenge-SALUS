"""downgrade: classic 8-byte frames, raw unauthenticated payloads, truncated authentic frames,
wrong lengths, extended-ID lookalikes and remote frames on the protected IDs. Needs no key.

A frame counts as forwarded when the measurement tap behind the gateway sees the same ID and bytes.
"""

from __future__ import annotations

import can

from cabinguard.attacks.core import (
    Attacker,
    AttackOptions,
    AttackResult,
    decode_acks,
    judge,
    oracle_state,
)
from cabinguard.protocol.ids import CanId, RequestType
from cabinguard.protocol.messages import MrmRequest
from cabinguard.protocol.secure_frame import FRAME_LEN

_PROTECTED = (CanId.MRM_REQUEST, CanId.DMS_STATUS, CanId.MRM_ACK, CanId.VEH_STATE)
_FD_SIZES = (12, 16, 24, 32, 48, 64)


def downgrade(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)
    att.drain()
    if opts.scenario:
        opts.scenario(True)
    seen = att.drain()
    authentic = [f for f in seen if f.can_id in (CanId.MRM_REQUEST, CanId.DMS_STATUS)
                 and len(f.data) == FRAME_LEN]
    base = oracle_state(opts)
    if opts.far_bus is not None:
        att.drain(opts.far_bus)
    sent: set[tuple[int, bytes]] = set()
    variants = 0

    def inject(ident: int, data: bytes, **kw) -> None:
        nonlocal variants
        variants += 1
        if not kw.get("extended") and not kw.get("remote"):
            sent.add((int(ident), data))
        att.send(int(ident), data, **kw)
        opts.sleep(0.06)  # stay under the gateway rate limit so the length check is what is tested

    raw = MrmRequest(RequestType.MRM_STOP, 20, True, att.rng.getrandbits(32)).pack()
    for ident in _PROTECTED:
        inject(ident, raw)  # 7 bytes: a bare payload with no tag at all
        inject(ident, raw + b"\x00", fd=False)  # classic 8-byte frame
        for size in (0, 1, 4, 8) + _FD_SIZES:
            inject(ident, att.rng.randbytes(size))
        inject(ident, att.rng.randbytes(FRAME_LEN), extended=True)  # same number, 29-bit ID
        inject(ident, b"", remote=True)
    for fr in authentic[:3]:  # authentic frames with the tag cut off, or padded
        inject(fr.can_id, fr.data[:12])
        inject(fr.can_id, fr.data[:16])
        inject(fr.can_id, fr.data + bytes(4))
    acks = decode_acks(att.wait(opts.settle_s))
    extra = {"variants": variants}
    evidence = [f"{variants} malformed or downgraded frames on {len(_PROTECTED)} protected IDs"]
    leaked = 0
    if opts.far_bus is not None:
        leaked = sum(1 for fr in att.drain(opts.far_bus)
                     if (fr.can_id, fr.data) in sent and not fr.extended)
        extra["forwarded_to_target"] = leaked
        evidence.append(f"{leaked} of them reached the other side of the gateway")
    else:
        evidence.append("WEAK: no measurement tap, forwarding not measured")
    res = judge("downgrade", att, acks, base=base, evidence=evidence, extra_observed=extra)
    if leaked:
        res.held = False
    return res
