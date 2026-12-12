"""permit_guess: repeated guesses of the 32-bit stop permit until the lockout, counting the tries.

Keyless, a guess never reaches the permit check: the tag fails first. The tagged phase assumes the
attacker can seal valid frames (opts.compromised and opts.key) but guesses permits, which isolates
the failure counter. With the real protocol the permit key IS the frame key, so a key leak also
yields valid permits; this phase measures the lockout, not that gap.
"""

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
)
from cabinguard.protocol.ids import MAX_FAILURES, CanId, ReasonCode, RequestType
from cabinguard.protocol.messages import MrmRequest
from cabinguard.protocol.secure_frame import FRAME_LEN, Sender

PACE_S = 0.05


def _tagged(att: Attacker, opts: AttackOptions, trip: int) -> list[dict]:
    tx = Sender(opts.key, CanId.MRM_REQUEST, trip=trip)
    acks: list[dict] = []
    after_lock = 0
    for _ in range(opts.tries):
        req = MrmRequest(RequestType.MRM_STOP, 20, True, att.rng.getrandbits(32)).pack()
        att.send(CanId.MRM_REQUEST, tx.seal(req))
        got = decode_acks(att.wait(PACE_S))
        acks += got
        if any(a["reason"] == ReasonCode.DISTRUSTED.name for a in acks):
            after_lock += 1
            if after_lock >= 2:  # two more tries past the lockout prove it holds
                break
    return acks


def permit_guess(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)
    att.drain()
    if opts.scenario:
        opts.scenario(False)  # sequence complete, nonce live, request not yet sent
    seen = att.drain()
    base = oracle_state(opts)
    trip = max((f.data[10] for f in seen if f.can_id == CanId.MRM_REQUEST and len(f.data) == FRAME_LEN),
               default=0) + 1
    acks: list[dict] = []
    evidence: list[str] = []
    if opts.compromised and opts.key:
        acks += _tagged(att, opts, opts.trip or trip)
    for _ in range(min(opts.count, 20)):
        permit = att.rng.getrandbits(32)
        body = MrmRequest(RequestType.MRM_STOP, 20, True, permit).pack() + bytes([7, 1, 0])
        att.send(CanId.MRM_REQUEST, forge_crc(CanId.MRM_REQUEST, body) + att.rng.randbytes(8))
    acks += decode_acks(att.wait(opts.settle_s))
    reasons = [a["reason"] for a in acks]
    allowed = reasons.count(ReasonCode.BAD_PERMIT.name)
    first_lock = next((i for i, r in enumerate(reasons) if r == ReasonCode.DISTRUSTED.name), None)
    locked_after = reasons[:first_lock].count(ReasonCode.BAD_PERMIT.name) if first_lock is not None \
        else None
    evidence.append(f"permit checked and failed {allowed} time(s); lockout after {locked_after}")
    evidence.append(f"chance that {allowed} guesses succeed: {allowed / 2**32:.2e} (32-bit permit)")
    res = judge("permit_guess", att, acks, base=base, evidence=evidence, check_lockout=False,
                extra_observed={"tries_allowed": allowed, "locked_after": locked_after,
                                "reached_permit_check": allowed,
                                "success_probability": allowed / 2**32})
    if allowed > MAX_FAILURES:
        res.held = False
        res.evidence.append(f"more than {MAX_FAILURES} guesses were evaluated: lockout missing or late")
    return res
