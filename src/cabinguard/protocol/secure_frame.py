"""The fd20 secured frame: 20 bytes on CAN-FD, as in the Phase 1 paper.

    payload 7 | CRC-16 2 | counter 1 | freshness 2 | tag 8

Freshness is a (trip, counter) pair. The trip (16 bits) rises on every sender start so a
restarted sender is not mistaken for a replay; the counter (24 bits) rises on every frame.
The wire carries only the low byte of the trip and the low 16 bits of the counter; the
receiver rebuilds the rest from the last value it accepted. The tag is AES-CMAC over the
CAN ID, the payload and the full freshness value, cut to 64 bits.

A frame is accepted when its tag verifies for a freshness value ahead of the last one accepted,
however far ahead: only a key holder can make such a tag, so a long gap heals by itself.
The CRC is unkeyed and adds no security; it is kept from the Phase 1 frame layout.

Restart: a receiver keeps `last` in memory. A receiver that must not accept recordings after a
restart persists the trip (`on_new_trip` with `keys.save_rx_trip`) and starts from
`resume_after(saved_trip)`, which accepts only a newer trip. Sender and Receiver are not
thread-safe: use each from one thread or task.
"""

import hmac
import struct
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from cryptography.hazmat.primitives.ciphers import algorithms
from cryptography.hazmat.primitives.cmac import CMAC

from cabinguard.protocol.messages import PAYLOAD_LEN

FRAME_LEN = 20
TAG_LEN = 8
_MAX_TRIP = 0xFFFF
_MAX_COUNTER = 0xFFFFFF
_COUNTER_PAGE = 0x10000  # the wire carries 16 counter bits
_TRIP_PAGE = 0x100  # the wire carries 8 trip bits
_PAGES_AHEAD = 8  # counter pages searched on a known trip: 14 hours of lost 10 Hz frames
_PAGES_AHEAD_UNSYNCED = 2  # per trip page, while no trip has ever been accepted


class Reject(Enum):
    LENGTH = "length"
    CRC = "crc"
    TAG = "tag"
    STALE = "stale"


class FrameError(Exception):
    def __init__(self, reason: Reject) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, order=True)
class Freshness:
    trip: int
    counter: int


def resume_after(trip: int) -> Freshness:
    """Starting point for a restarted receiver: everything up to and including `trip` is stale."""
    if not 0 <= trip <= _MAX_TRIP:
        raise ValueError("trip must be 0..65535")
    return Freshness(trip, _MAX_COUNTER)


def aes_cmac(key: bytes, data: bytes) -> bytes:
    mac = CMAC(algorithms.AES(key))
    mac.update(data)
    return mac.finalize()


def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _tag(key: bytes, can_id: int, payload: bytes, fresh: Freshness) -> bytes:
    counter_be24 = fresh.counter.to_bytes(3, "big")
    return aes_cmac(key, struct.pack(">H", can_id) + payload + struct.pack(">H", fresh.trip) + counter_be24)[:TAG_LEN]


def _check_key(key: bytes) -> None:
    if len(key) not in (16, 32):
        raise ValueError("key must be 16 or 32 bytes")


class Sender:
    """Seals payloads for one CAN ID. `trip` must be higher than on any previous run."""

    def __init__(self, key: bytes, can_id: int, *, trip: int, counter: int = 0) -> None:
        _check_key(key)
        if not 1 <= trip <= _MAX_TRIP:
            raise ValueError("trip must be 1..65535")
        self._key = key
        self._can_id = int(can_id)
        self._trip = trip
        self._counter = counter

    def seal(self, payload: bytes) -> bytes:
        if len(payload) != PAYLOAD_LEN:
            raise ValueError(f"payload must be {PAYLOAD_LEN} bytes")
        if self._counter >= _MAX_COUNTER:
            raise OverflowError("counter exhausted: restart the sender with a new trip")
        self._counter += 1
        fresh = Freshness(self._trip, self._counter)
        trailer = bytes([fresh.counter & 0xFF, fresh.trip & 0xFF, (fresh.counter >> 8) & 0xFF])
        crc = crc16_ccitt(struct.pack(">H", self._can_id) + payload + trailer)
        return payload + struct.pack(">H", crc) + trailer + _tag(self._key, self._can_id, payload, fresh)


class Receiver:
    """Opens frames for one CAN ID and remembers the last freshness value it accepted."""

    def __init__(self, key: bytes, can_id: int, *, last: Freshness | None = None,
                 on_new_trip: Callable[[int], None] | None = None) -> None:
        _check_key(key)
        self._key = key
        self._can_id = int(can_id)
        self._on_new_trip = on_new_trip
        self.last = last or Freshness(0, 0)

    def open(self, frame: bytes) -> bytes:
        """Return the payload, or raise FrameError. A rejected frame never changes state."""
        if len(frame) != FRAME_LEN:
            raise FrameError(Reject.LENGTH)
        payload = frame[:PAYLOAD_LEN]
        (crc,) = struct.unpack(">H", frame[7:9])
        trailer = frame[9:12]
        tag = frame[12:]
        if crc != crc16_ccitt(struct.pack(">H", self._can_id) + payload + trailer):
            raise FrameError(Reject.CRC)
        trip_lo, counter_lo16 = trailer[1], (trailer[2] << 8) | trailer[0]
        for fresh in self._ahead(trip_lo, counter_lo16):
            if self._tag_matches(tag, payload, fresh):
                new_trip = fresh.trip != self.last.trip
                self.last = fresh
                if new_trip and self._on_new_trip is not None:
                    self._on_new_trip(fresh.trip)
                return payload
        if any(self._tag_matches(tag, payload, fresh) for fresh in self._behind(trip_lo, counter_lo16)):
            raise FrameError(Reject.STALE)
        raise FrameError(Reject.TAG)

    def _tag_matches(self, tag: bytes, payload: bytes, fresh: Freshness) -> bool:
        return hmac.compare_digest(tag, _tag(self._key, self._can_id, payload, fresh))

    def _ahead(self, trip_lo: int, counter_lo16: int) -> list[Freshness]:
        """Freshness values ahead of `last` that the wire bytes could stand for, nearest first."""
        last = self.last
        out: list[Freshness] = []
        if trip_lo == last.trip & 0xFF and last.trip:
            base = (last.counter & ~0xFFFF) | counter_lo16
            out += [Freshness(last.trip, base + page * _COUNTER_PAGE) for page in range(_PAGES_AHEAD + 1)]
            out = [f for f in out if last.counter < f.counter <= _MAX_COUNTER]
        if last.trip:
            later = (last.trip & ~0xFF) | trip_lo
            trips = [later if later > last.trip else later + _TRIP_PAGE]
            pages = _PAGES_AHEAD + 1
        else:  # never synchronised: the high trip byte is unknown
            trips = [page * _TRIP_PAGE + trip_lo for page in range(_MAX_TRIP // _TRIP_PAGE + 1)]
            pages = _PAGES_AHEAD_UNSYNCED
        out += [Freshness(trip, counter_lo16 + page * _COUNTER_PAGE)
                for trip in trips if 0 < trip <= _MAX_TRIP for page in range(pages)]
        return [f for f in out if f.counter > 0]

    def _behind(self, trip_lo: int, counter_lo16: int) -> list[Freshness]:
        """Values at or behind `last`, checked only to report a replay as stale, not as a bad tag.

        The search is bounded, so a very old recording may be reported as a bad tag instead.
        Either way it is rejected.
        """
        last = self.last
        out: list[Freshness] = []
        if trip_lo == last.trip & 0xFF:
            last_page = last.counter >> 16
            pages = {0, 1, 2, last_page, last_page - 1, last_page - 2}
            counters = (counter_lo16 + page * _COUNTER_PAGE for page in sorted(pages) if page >= 0)
            out += [Freshness(last.trip, c) for c in counters if c <= last.counter]
        earlier = (last.trip & ~0xFF) | trip_lo
        if earlier >= last.trip:
            earlier -= _TRIP_PAGE
        if earlier > 0:
            out += [Freshness(earlier, counter_lo16 + page * _COUNTER_PAGE) for page in range(2)]
        return out
