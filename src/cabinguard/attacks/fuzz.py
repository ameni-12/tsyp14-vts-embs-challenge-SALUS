"""fuzz: seeded random IDs, lengths, flags and bytes, with a share of frames that carry a valid
CRC so they get past the cheap check and exercise freshness reconstruction and the tag check."""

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
from cabinguard.protocol.ids import CanId

_LENGTHS = (*range(9), 12, 16, 20, 20, 20, 24, 32, 48, 64)
_PROTECTED = (CanId.MRM_REQUEST, CanId.DMS_STATUS, CanId.MRM_ACK, CanId.VEH_STATE, CanId.EMERGENCY_INFO)


def fuzz(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)
    att.drain()
    base = oracle_state(opts)
    rng = att.rng
    kinds = {"random": 0, "protected_id": 0, "crc_valid": 0, "extended": 0, "remote": 0}
    for i in range(opts.count):
        if rng.random() < 0.5:
            ident, kind = int(rng.choice(_PROTECTED)), "protected_id"
        else:
            ident, kind = rng.randrange(0x800), "random"
        length = rng.choice(_LENGTHS)
        data = rng.randbytes(length)
        extended, remote = rng.random() < 0.15, rng.random() < 0.05
        if length == 20 and not extended and rng.random() < 0.5:
            data = forge_crc(ident, data[:10]) + data[12:]  # valid CRC: reaches the tag check
            kind = "crc_valid"
        kinds["extended" if extended else "remote" if remote else kind] += 1
        att.send(ident | (0x1000 if extended else 0), data, extended=extended, remote=remote)
        if i % 5 == 4:
            opts.sleep(0.01)
    acks = decode_acks(att.wait(opts.settle_s))
    ev = [f"{att.sent} seeded frames (seed {opts.seed}): {kinds}"]
    return judge("fuzz", att, acks, base=base, evidence=ev,
                 extra_observed={"seed": opts.seed, "mix": kinds})
