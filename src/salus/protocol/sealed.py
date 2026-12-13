"""The sealed emergency report (0x1A1): the only place the medical event class travels.

    nonce 12 | ciphertext 36 | tag 16   = 64 bytes, AES-256-GCM (one CAN FD frame)

Version 2 adds the live readings at the stop (vitals): pulse rate, the pulse model's
irregular-rhythm percentage, the ECG rate and share of ventricular beats, and whether those
readings were simulated (demo). 0 / 255 mean "not measured".

Version 3 adds the ECG beat model's rhythm verdict (EcgRhythm) and the breathing rate from the
seat-belt sensor (255: not measured, 0: breathing has stopped). Both are readings for the
emergency centre: neither changes the event class or the decision to stop. 9 bytes are
reserved (zero).

Only the DMS and the emergency centre hold the key. The gateway forwards the blob unread.
"""

import secrets
import struct
from dataclasses import dataclass
from enum import IntEnum

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from salus.protocol.ids import SEALED_LEN, CanId, EventClass, Family

_VERSION = 3
_NONCE_LEN = 12
_AAD = b"CG-EMG-1" + struct.pack(">H", CanId.EMERGENCY_INFO)
_LAYOUT = ">BBBBIiiBBHBBBBBBB9x"  # 36 bytes
NOT_MEASURED = 255


class EcgRhythm(IntEnum):
    """What the ECG beat model saw in the last 30 s. Only the classes it detects reliably on
    MIT-BIH test patients are named (normal and ventricular beats); S and F are never claimed."""

    NOT_MEASURED = 0
    NORMAL_BEATS = 1  # beats found, ventricular share below the "frequent" level
    FREQUENT_VENTRICULAR = 2  # at least FREQUENT_V_PCT % ventricular beats
    NO_BEATS = 3  # the strap had beats, then none for several seconds (arrest or lost contact)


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
    pulse_bpm: int = 0  # 0: no pulse measured (or none found)
    pulse_irregular_pct: int = NOT_MEASURED
    ecg_bpm: int = 0
    ecg_ventricular_pct: int = NOT_MEASURED
    vitals_simulated: bool = False
    ecg_rhythm: EcgRhythm = EcgRhythm.NOT_MEASURED
    breaths_per_min: int = NOT_MEASURED  # 0: breathing has stopped


def seal(key: bytes, info: EmergencyInfo) -> bytes:
    if len(key) != 32:
        raise ValueError("the emergency-centre key must be 32 bytes")
    if not 0 <= info.confidence_pct <= 100:
        raise ValueError("confidence_pct must be 0..100")
    families = sum(1 << int(f) for f in info.families)
    try:
        plain = struct.pack(_LAYOUT, _VERSION, int(info.event_class), info.confidence_pct, families,
                            info.unix_time, round(info.lat_deg * 1e5), round(info.lon_deg * 1e5),
                            info.speed_kmh, info.occupants, info.event_id, info.pulse_bpm,
                            info.pulse_irregular_pct, info.ecg_bpm, info.ecg_ventricular_pct,
                            int(info.vitals_simulated), int(info.ecg_rhythm), info.breaths_per_min)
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
    (version, cls, conf, families, t, lat, lon, speed, occupants, event_id, pulse, irregular,
     ecg_bpm, ventricular, flags, rhythm, breaths) = struct.unpack(_LAYOUT, plain)
    if version != _VERSION:
        raise SealError(f"unsupported version {version}")
    try:
        event_class = EventClass(cls)
        ecg_rhythm = EcgRhythm(rhythm)
    except ValueError as exc:
        raise SealError("unknown event class or rhythm") from exc
    return EmergencyInfo(event_class, conf, frozenset(f for f in Family if families & (1 << int(f))),
                         t, lat / 1e5, lon / 1e5, speed, event_id, occupants, pulse, irregular,
                         ecg_bpm, ventricular, bool(flags & 1), ecg_rhythm, breaths)
