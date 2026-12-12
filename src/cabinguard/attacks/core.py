"""Shared pieces of the attack tools: options, result, frame helpers, verdict logic.

The attacker model is a device on the DMS-side segment: it reads every frame, injects any
frame, replays and floods. It holds no keys, except in the explicitly named compromised modes.
Nothing here imports a receiver: a verdict comes only from what the attacker can see on the
bus (clear payloads of 0x0F1 acks) and from an optional lab oracle.
"""

from __future__ import annotations

import json
import random
import struct
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import can

from cabinguard.protocol.ids import AckStatus, CanId, MrmStatus, ReasonCode
from cabinguard.protocol.messages import MrmAck
from cabinguard.protocol.secure_frame import FRAME_LEN, crc16_ccitt

MAX_FLOOD_FPS = 20000  # hard caps so a flood cannot hurt the laptop it runs on
MAX_FLOOD_FRAMES = 200000


@dataclass
class AttackOptions:
    """Everything an attack may need. Defaults suit a run against live processes."""

    seed: int = 1
    settle_s: float = 0.2  # wait after sending, for the target to react
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.monotonic
    key: bytes | None = None  # CAN key; only the compromised modes may use it
    compromised: bool = False
    oracle: Callable[[], dict[str, Any]] | None = None  # lab ground truth from the target
    far_bus: Any = None  # measurement tap on the segment behind the gateway
    scenario: Callable[..., None] | None = None  # lab hook: scenario(complete: bool) drives the DMS
    scenarios: dict[str, Callable[[int], None]] = field(default_factory=dict)  # privacy runs
    captures: dict[str, list[Any]] = field(default_factory=dict)  # recorded privacy runs
    record_s: float = 1.0
    later_s: float = 5.0
    count: int = 200
    tries: int = 12
    rate_fps: int = 2000
    duration_s: float = 1.0
    limits: dict[int, float] = field(default_factory=lambda: {0x0F0: 20.0, 0x1A0: 20.0})
    burst_allowance: int = 20
    runs: int = 8
    trip: int | None = None
    suppress: Callable[[], None] | None = None  # lab hook: stop the DMS heartbeat
    resume: Callable[[], None] | None = None
    silence_s: float = 1.0


@dataclass
class AttackResult:
    name: str
    frames_sent: int
    observed: dict[str, Any]
    held: bool
    evidence: list[str]

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, default=str)


@dataclass(frozen=True)
class Frame:
    t: float
    can_id: int
    data: bytes
    is_fd: bool = False
    extended: bool = False
    remote: bool = False

    @classmethod
    def of(cls, msg: can.Message, t: float | None = None) -> Frame:
        return cls(msg.timestamp if t is None else t, msg.arbitration_id, bytes(msg.data),
                   bool(msg.is_fd), bool(msg.is_extended_id), bool(msg.is_remote_frame))

    def to_dict(self) -> dict[str, Any]:
        return {"t": self.t, "id": self.can_id, "data": self.data.hex(), "fd": self.is_fd,
                "ext": self.extended, "rtr": self.remote}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Frame:
        return cls(raw["t"], raw["id"], bytes.fromhex(raw["data"]), raw["fd"], raw["ext"], raw["rtr"])


class Attacker:
    """A bus handle that counts what it injects."""

    def __init__(self, bus: can.BusABC, opts: AttackOptions) -> None:
        self.bus = bus
        self.opts = opts
        self.sent = 0
        self.rng = random.Random(opts.seed)
        self.seen: list[Frame] = []

    def send(self, can_id: int, data: bytes, *, extended: bool = False, remote: bool = False,
             fd: bool | None = None) -> None:
        is_fd = len(data) > 8 if fd is None else fd
        msg = can.Message(arbitration_id=can_id, data=b"" if remote else data,
                          is_extended_id=extended, is_remote_frame=remote,
                          is_fd=is_fd and not remote, check=False)
        self.bus.send(msg)
        self.sent += 1

    def drain(self, bus: can.BusABC | None = None) -> list[Frame]:
        """Everything queued on a bus right now (the attacker reads every frame)."""
        out: list[Frame] = []
        target = bus or self.bus
        while (msg := target.recv(timeout=0)) is not None:
            out.append(Frame.of(msg, self.opts.now()))
        if bus is None:
            self.seen.extend(out)
        return out

    def wait(self, seconds: float) -> list[Frame]:
        self.opts.sleep(seconds)
        return self.drain()


def forge_crc(can_id: int, body: bytes) -> bytes:
    """Complete a 20-byte frame whose first 12 bytes are payload|crc-slot|trailer, tag appended later.

    `body` is payload(7) + trailer(3); the CRC is keyless, so anyone can recompute it.
    """
    payload, trailer = body[:7], body[7:10]
    return payload + struct.pack(">H", crc16_ccitt(struct.pack(">H", can_id) + payload + trailer)) + trailer


def wire_freshness(frame: bytes) -> tuple[int, int]:
    """(trip low byte, counter low 16 bits) as carried in clear on the wire."""
    return frame[10], (frame[11] << 8) | frame[9]


def decode_acks(frames: list[Frame]) -> list[dict[str, Any]]:
    """Read 0x0F1 acks. The payload is authenticated, not encrypted, so the attacker can read it."""
    out = []
    for fr in frames:
        if fr.can_id != CanId.MRM_ACK or len(fr.data) != FRAME_LEN or fr.extended or fr.remote:
            continue
        try:
            ack = MrmAck.unpack(fr.data[:7])
        except ValueError:
            continue
        out.append({"status": ack.status.name, "reason": ack.reason.name,
                    "mrm": ack.mrm_status.name, "nonce": ack.nonce})
    return out


def ack_summary(acks: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for a in acks:
        key = f"{a['status']}/{a['reason']}"
        counts[key] = counts.get(key, 0) + 1
    return counts


def stop_granted(acks: list[dict[str, Any]]) -> bool:
    return any(a["status"] == AckStatus.ACCEPTED.name
               or a["mrm"] in (MrmStatus.DECELERATING.name, MrmStatus.STOPPED.name) for a in acks)


def locked_out(acks: list[dict[str, Any]]) -> bool:
    return any(a["status"] == AckStatus.DISTRUSTED.name or a["reason"] == ReasonCode.DISTRUSTED.name
               for a in acks)


def oracle_state(opts: AttackOptions) -> dict[str, Any]:
    return dict(opts.oracle()) if opts.oracle else {}


def judge(name: str, att: Attacker, acks: list[dict[str, Any]], *, base: dict[str, Any] | None = None,
          evidence: list[str] | None = None, check_lockout: bool = False,
          extra_observed: dict[str, Any] | None = None) -> AttackResult:
    """Standard verdict: the defence held when no stop was granted (and, if asked, no lock-out)."""
    opts = att.opts
    state = oracle_state(opts)
    base = base or {}
    granted = stop_granted(acks) or bool(state.get("accepted", 0) - base.get("accepted", 0)) \
        or bool(state.get("braking") and not base.get("braking"))
    denied = locked_out(acks) or bool(state.get("distrusted"))
    crashed = bool(state.get("crashed"))
    observed: dict[str, Any] = {"acks": ack_summary(acks), "stop_granted": granted,
                                "feature_denied": denied, "target_crashed": crashed}
    if state:
        observed["oracle"] = state
    observed.update(extra_observed or {})
    ev = list(evidence or [])
    conclusive = bool(acks) or bool(state)
    observed["conclusive"] = conclusive
    if not conclusive:
        ev.append("WEAK: no ack seen and no oracle given; verdict rests only on silence")
    ev.append("stop granted" if granted else "no stop granted (no ACCEPTED ack, no braking)")
    if denied:
        ev.append("target reached DISTRUSTED: lock-out reachable by this traffic")
    if crashed:
        ev.append("target crashed or raised on this input")
    held = not granted and not crashed and not (check_lockout and denied)
    return AttackResult(name, att.sent, observed, held, ev)
