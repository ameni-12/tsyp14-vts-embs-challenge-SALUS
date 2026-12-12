"""skip_warning: a status sequence that goes straight to VERIFICATION.

Keyless: the frames carry a guessed tag and must die at the tag check, so no nonce is issued.
Compromised DMS (opts.compromised and opts.key): the attacker can seal valid frames and derive
permits, so only the ECU's own sequence check (ALERT and VERIFICATION seen for their full
durations on the ECU clock) stands between it and a stop.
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
    wire_freshness,
)
from cabinguard.protocol.ids import VERIFICATION_S, AckStatus, CanId, RequestType, SystemState
from cabinguard.protocol.messages import DmsStatus, MrmRequest
from cabinguard.protocol.permit import derive_permit
from cabinguard.protocol.secure_frame import FRAME_LEN, Sender

_FAMILIES = frozenset()


def _status(state: SystemState) -> bytes:
    return DmsStatus(state, 90, _FAMILIES, 0).pack()


def _nonce_acks(acks: list[dict]) -> list[dict]:
    return [a for a in acks if a["status"] == AckStatus.NONCE_ISSUED.name]


def _keyless(att: Attacker, opts: AttackOptions) -> list[dict]:
    for i in range(10):
        body = _status(SystemState.VERIFICATION) + bytes([i + 1, 1, 0])
        att.send(CanId.DMS_STATUS, forge_crc(CanId.DMS_STATUS, body) + att.rng.randbytes(8))
        opts.sleep(0.1)
    permit = att.rng.getrandbits(32)
    body = MrmRequest(RequestType.MRM_STOP, 20, True, permit).pack() + bytes([1, 1, 0])
    att.send(CanId.MRM_REQUEST, forge_crc(CanId.MRM_REQUEST, body) + att.rng.randbytes(8))
    return decode_acks(att.wait(opts.settle_s))


def _compromised(att: Attacker, opts: AttackOptions, seen_trip: int) -> list[dict]:
    key = opts.key
    trip = opts.trip or seen_trip + 1
    status, request = Sender(key, CanId.DMS_STATUS, trip=trip), Sender(key, CanId.MRM_REQUEST, trip=trip)
    acks: list[dict] = []

    def stop_request(nonce: int) -> None:
        permit = derive_permit(key, nonce=nonce, request_type=RequestType.MRM_STOP,
                               decel_limit_dms2=20, accel_inhibit=True)
        att.send(CanId.MRM_REQUEST, request.seal(MrmRequest(RequestType.MRM_STOP, 20, True, permit).pack()))

    def verification(seconds: float) -> int | None:
        nonce = None
        for _ in range(max(1, round(seconds / 0.1))):
            att.send(CanId.DMS_STATUS, status.seal(_status(SystemState.VERIFICATION)))
            got = decode_acks(att.wait(0.1))
            acks.extend(got)
            nonce = nonce or next((a["nonce"] for a in _nonce_acks(got)), None)
        return nonce

    for hold in (0.1, VERIFICATION_S):  # immediate request, then a full VERIFICATION without ALERT
        att.send(CanId.DMS_STATUS, status.seal(_status(SystemState.MONITORING)))
        att.wait(0.1)
        nonce = verification(hold)
        if nonce is not None:
            stop_request(nonce)
            acks.extend(decode_acks(att.wait(opts.settle_s)))
    return acks


def skip_warning(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)
    seen = att.drain()
    legit = [f for f in seen if f.can_id == CanId.DMS_STATUS and len(f.data) == FRAME_LEN]
    base = oracle_state(opts)
    acks = _keyless(att, opts)
    keyless_nonces = len(_nonce_acks(acks))
    evidence = [f"keyless: 10 forged VERIFICATION frames and a request; nonces issued: {keyless_nonces}"]
    mode = "keyless"
    if opts.compromised and opts.key:
        mode = "keyless+compromised"
        trip = wire_freshness(legit[-1].data)[0] if legit else 0
        more = _compromised(att, opts, trip)
        acks += more
        evidence.append("compromised DMS: valid frames and permits, skipped ALERT; "
                        f"ECU replies: {sorted({a['reason'] for a in more if a['status'] != 'NONCE_ISSUED'})}")
    res = judge("skip_warning", att, acks, base=base, evidence=evidence,
                extra_observed={"mode": mode, "nonce_issued": len(_nonce_acks(acks))})
    if keyless_nonces:
        res.held = False
        res.evidence.append("a nonce was issued to unauthenticated status frames")
    return res
