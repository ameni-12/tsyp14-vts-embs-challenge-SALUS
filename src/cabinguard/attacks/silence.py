"""silence: the status heartbeat stops (jammed, suppressed or the DMS died) while the ECU is at its
most exposed, with the sequence complete and a nonce live. Nothing may brake.

The tool sends nothing itself. opts.suppress / opts.resume are lab hooks that stop and restart the
real DMS heartbeat; without them the operator stops it, and the tool only observes.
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
from cabinguard.protocol.ids import STATUS_TIMEOUT_S, CanId, ReasonCode


def silence(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)
    att.drain()
    if opts.scenario:
        opts.scenario(False)  # sequence complete, nonce live, request not yet sent
    before = att.drain()
    beats = [f for f in before if f.can_id == CanId.DMS_STATUS]
    base = oracle_state(opts)
    if opts.suppress:
        opts.suppress()
    acks: list[dict] = []
    heard_during = 0
    steps = max(1, round(opts.silence_s / 0.1))
    for _ in range(steps):
        got = att.wait(0.1)
        heard_during += sum(1 for f in got if f.can_id == CanId.DMS_STATUS)
        acks += decode_acks(got)
    if opts.resume:
        opts.resume()
    flagged = any(a["reason"] == ReasonCode.DMS_LOST.name for a in acks) \
        or bool(oracle_state(opts).get("dms_lost"))
    gap = (f"{len(beats)} heartbeats before, {heard_during} during {opts.silence_s}s of silence "
           f"(ECU timeout {STATUS_TIMEOUT_S}s)")
    ev = [gap, f"DMS loss flagged: {flagged}"]
    return judge("silence", att, acks, base=base, evidence=ev,
                 extra_observed={"heartbeats_before": len(beats), "heartbeats_during": heard_during,
                                 "dms_lost_flagged": flagged})
