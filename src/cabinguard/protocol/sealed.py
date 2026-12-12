"""The sealed emergency report (0x1A1): the only place the medical event class travels.

    nonce 12 | ciphertext 20 | tag 16   = 48 bytes, AES-256-GCM

Only the DMS and the emergency centre hold the key. The gateway forwards the blob unread.
"""

import secrets
import struct
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cabinguard.protocol.ids import SEALED_LEN, CanId, EventClass, Family

_VERSION = 1
_NONCE_LEN = 12
_AAD = b"CG-EMG-1" + struct.pack(">H", CanId.EMERGENCY_INFO)
_LAYOUT = ">BBBBIiiBBH"  # 20 bytes


class SealError(Exception):
    """The blob is not a report sealed under this key."""


@dataclass(frozen=True)
class EmergencyInfo:
    event_class: EventClass
    confidence_pct: int
    families: frozenset[Family]  # families that fired
    unix_time: int
    lat_deg: float
    lon_deg: float
    speed_kmh: int
    event_id: int
    occupants: int = 1


def seal(key: bytes, info: EmergencyInfo) -> bytes:
    if len(key) != 32:
        raise ValueError("the emergency-centre key must be 32 bytes")
    if not 0 <= info.confidence_pct <= 100:
        raise ValueError("confidence_pct must be 0..100")
    families = sum(1 << int(f) for f in info.families)
    try:
        plain = struct.pack(_LAYOUT, _VERSION, int(info.event_class), info.confidence_pct, families,
                            info.unix_time, round(info.lat_deg * 1e5), round(info.lon_deg * 1e5),
                            info.speed_kmh, info.occupants, info.event_id)
    except struct.error as exc:
        raise ValueError(f"emergency report field out of range: {exc}") from exc
    nonce = secrets.token_bytes(_NONCE_LEN)
    return nonce + AESGCM(key).encrypt(nonce, plain, _AAD)


def open_sealed(key: bytes, blob: bytes) -> EmergencyInfo:
    if len(blob) != SEALED_LEN:
        raise SealError("wrong length")
    try:
        plain = AESGCM(key).decrypt(blob[:_NONCE_LEN], blob[_NONCE_LEN:], _AAD)
    except (InvalidTag, ValueError) as exc:
        raise SealError("authentication failed") from exc
    version, cls, conf, families, t, lat, lon, speed, occupants, event_id = struct.unpack(_LAYOUT, plain)
    if version != _VERSION:
        raise SealError(f"unsupported version {version}")
    try:
        event_class = EventClass(cls)
    except ValueError as exc:
        raise SealError("unknown event class") from exc
    return EmergencyInfo(event_class, conf, frozenset(f for f in Family if families & (1 << int(f))),
                         t, lat / 1e5, lon / 1e5, speed, event_id, occupants)
