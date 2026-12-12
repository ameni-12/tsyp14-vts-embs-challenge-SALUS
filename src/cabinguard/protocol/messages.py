"""Seven-byte payloads of the clear (authenticated, not encrypted) CAN messages.

None of these carries the medical event class: that travels only in the sealed 0x1A1 blob.
"""

import struct
from dataclasses import dataclass

from cabinguard.protocol.ids import (
    AckStatus,
    Family,
    MrmStatus,
    ReasonCode,
    RequestType,
    SystemState,
)

PAYLOAD_LEN = 7


def _u8(name: str, value: int) -> int:
    if not 0 <= value <= 0xFF:
        raise ValueError(f"{name} must fit in one byte, got {value}")
    return value


def _check_len(raw: bytes) -> None:
    if len(raw) != PAYLOAD_LEN:
        raise ValueError(f"payload must be {PAYLOAD_LEN} bytes, got {len(raw)}")


@dataclass(frozen=True)
class DmsStatus:
    """0x1A0. Heartbeat from the DMS: what state it is in.

    The frame is authenticated, not encrypted. `confidence_pct` and `healthy` differ between
    kinds of medical event, so the DMS sends them as 0 and empty; the fields stay in the layout.
    """

    state: SystemState
    confidence_pct: int
    healthy: frozenset[Family]
    fault: int

    def pack(self) -> bytes:
        if not 0 <= self.confidence_pct <= 100:
            raise ValueError(f"confidence_pct must be 0..100, got {self.confidence_pct}")
        flags = sum(1 << int(f) for f in self.healthy)
        return bytes([int(self.state), self.confidence_pct, flags, _u8("fault", self.fault), 0, 0, 0])

    @classmethod
    def unpack(cls, raw: bytes) -> "DmsStatus":
        _check_len(raw)
        healthy = frozenset(f for f in Family if raw[2] & (1 << int(f)))
        status = cls(SystemState(raw[0]), raw[1], healthy, raw[3])
        if status.confidence_pct > 100:
            raise ValueError(f"confidence_pct must be 0..100, got {status.confidence_pct}")
        return status


@dataclass(frozen=True)
class MrmRequest:
    """0x0F0. The DMS asks for a stop. decel_limit_dms2 is in units of 0.1 m/s^2."""

    request_type: RequestType
    decel_limit_dms2: int
    accel_inhibit: bool
    permit: int

    def pack(self) -> bytes:
        if not 0 <= self.permit <= 0xFFFFFFFF:
            raise ValueError("permit must fit in 32 bits")
        return struct.pack(
            ">BBBI",
            int(self.request_type),
            _u8("decel_limit_dms2", self.decel_limit_dms2),
            int(self.accel_inhibit),
            self.permit,
        )

    @classmethod
    def unpack(cls, raw: bytes) -> "MrmRequest":
        _check_len(raw)
        rtype, decel, inhibit, permit = struct.unpack(">BBBI", raw)
        if inhibit not in (0, 1):
            raise ValueError(f"accel_inhibit must be 0 or 1, got {inhibit}")
        return cls(RequestType(rtype), decel, bool(inhibit), permit)


@dataclass(frozen=True)
class MrmAck:
    """0x0F1. The ECU's answer: nonce for the permit, accept or reject with a reason, progress."""

    status: AckStatus
    reason: ReasonCode
    mrm_status: MrmStatus
    nonce: int

    def pack(self) -> bytes:
        if not 0 <= self.nonce <= 0xFFFFFFFF:
            raise ValueError("nonce must fit in 32 bits")
        return struct.pack(">BBBI", int(self.status), int(self.reason), int(self.mrm_status), self.nonce)

    @classmethod
    def unpack(cls, raw: bytes) -> "MrmAck":
        _check_len(raw)
        status, reason, mrm, nonce = struct.unpack(">BBBI", raw)
        return cls(AckStatus(status), ReasonCode(reason), MrmStatus(mrm), nonce)


@dataclass(frozen=True)
class VehState:
    """0x2A0. Vehicle signals mirrored to the DMS. flags bits are VehFlag positions."""

    speed_kmh: float
    steering_deg: float
    accel_pct: int
    brake_pct: int
    flags: int

    def pack(self) -> bytes:
        speed = round(self.speed_kmh * 100)
        steering = round(self.steering_deg * 10)
        if not 0 <= speed <= 0xFFFF:
            raise ValueError(f"speed_kmh out of range: {self.speed_kmh}")
        if not -0x8000 <= steering <= 0x7FFF:
            raise ValueError(f"steering_deg out of range: {self.steering_deg}")
        for name in ("accel_pct", "brake_pct"):
            if not 0 <= getattr(self, name) <= 100:
                raise ValueError(f"{name} must be 0..100")
        return struct.pack(">HhBBB", speed, steering, self.accel_pct, self.brake_pct, _u8("flags", self.flags))

    @classmethod
    def unpack(cls, raw: bytes) -> "VehState":
        _check_len(raw)
        speed, steering, accel, brake, flags = struct.unpack(">HhBBB", raw)
        if accel > 100 or brake > 100:
            raise ValueError("pedal percentage above 100")
        return cls(speed / 100, steering / 10, accel, brake, flags)
