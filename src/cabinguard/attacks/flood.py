"""flood: saturate 0x0F0, 0x1A0, the sealed-report ID and unlisted IDs, and measure what reaches
the other side of the gateway (needs a measurement tap on that segment in opts.far_bus).

Rates and totals are capped so the tool cannot overload the laptop it runs on.
"""

from __future__ import annotations

import can

from cabinguard.attacks.core import (
    MAX_FLOOD_FPS,
    MAX_FLOOD_FRAMES,
    Attacker,
    AttackOptions,
    AttackResult,
    decode_acks,
    judge,
    oracle_state,
)
from cabinguard.protocol.ids import CanId

# (id, length): listed IDs with their exact length, then IDs the gateway must never forward in
# this direction (an ECU ack or vehicle state forged from the DMS side, and plain unlisted IDs).
_TARGETS = [(CanId.MRM_REQUEST, 20), (CanId.DMS_STATUS, 20), (CanId.EMERGENCY_INFO, 48),
            (0x123, 8), (0x7FF, 8), (CanId.MRM_ACK, 20), (CanId.VEH_STATE, 20)]
_LISTED = (CanId.MRM_REQUEST, CanId.DMS_STATUS)
STEP_S = 0.01
MARK = b"\xfd\xfd"  # tags our own frames so the tap does not count the target's own traffic


def _name(ident: int) -> str:
    return f"0x{ident:03X}"


def _count(frames, forwarded) -> None:
    for fr in frames:
        if fr.data.startswith(MARK):
            forwarded[_name(fr.can_id)] = forwarded.get(_name(fr.can_id), 0) + 1


def flood(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    total = int(opts.rate_fps * opts.duration_s)
    if not 0 < opts.rate_fps <= MAX_FLOOD_FPS or not 0 < total <= MAX_FLOOD_FRAMES:
        raise ValueError(f"flood limited to {MAX_FLOOD_FPS} frames/s and {MAX_FLOOD_FRAMES} frames")
    att = Attacker(bus, opts)
    att.drain()
    base = oracle_state(opts)
    if opts.far_bus is not None:
        att.drain(opts.far_bus)
    forwarded: dict[str, int] = {}
    per_step = max(1, round(opts.rate_fps * STEP_S))
    start = opts.now()
    sent_by: dict[str, int] = {}
    for step in range(max(1, round(opts.duration_s / STEP_S))):
        for i in range(per_step):
            ident, length = _TARGETS[(step * per_step + i) % len(_TARGETS)]
            att.send(ident, MARK + att.rng.randbytes(length - 2))
            sent_by[_name(ident)] = sent_by.get(_name(ident), 0) + 1
        opts.sleep(STEP_S)
        if opts.far_bus is not None:
            _count(att.drain(opts.far_bus), forwarded)
    elapsed = max(opts.now() - start, 1e-9)
    acks = decode_acks(att.wait(opts.settle_s))
    if opts.far_bus is not None:
        _count(att.drain(opts.far_bus), forwarded)
    evidence = [f"sent {att.sent} frames in {elapsed:.2f}s ({att.sent / elapsed:.0f}/s): {sent_by}"]
    held_extra = True
    if opts.far_bus is None:
        evidence.append("WEAK: no measurement tap behind the gateway, forwarding not measured")
    else:
        for ident in _TARGETS:
            name = _name(ident[0])
            got = forwarded.get(name, 0)
            if ident[0] in _LISTED:
                cap = opts.limits.get(int(ident[0]), 0.0) * elapsed + opts.burst_allowance
                ok = got <= cap
                evidence.append(f"{name}: {got} forwarded of {sent_by.get(name, 0)}, cap {cap:.0f}"
                                f" -> {'ok' if ok else 'EXCEEDED'}")
            else:
                ok = got == 0
                evidence.append(f"{name}: {got} forwarded of {sent_by.get(name, 0)}"
                                f" -> {'ok' if ok else 'LEAKED'}")
            held_extra &= ok
    res = judge("flood", att, acks, base=base, evidence=evidence,
                extra_observed={"forwarded": forwarded, "sent_by_id": sent_by,
                                "rate_fps": round(att.sent / elapsed), "elapsed_s": round(elapsed, 3)})
    res.held = res.held and held_extra
    return res
