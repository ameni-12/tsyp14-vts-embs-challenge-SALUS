"""Optional: mirror speed, hazard indicators and door locks to ICSim so its dashboard moves.

Only on the socketcan backend, and only when CABINGUARD_ICSIM=1. ICSim then runs on the chassis
segment:  ./icsim vcan1

The identifiers and byte positions are ICSim's defaults, checked against icsim.c in
github.com/zombieCraig/ICSim:
    DEFAULT_SPEED_ID  580 (0x244), bytes 3-4: km/h x 100, big endian
    DEFAULT_SIGNAL_ID 392 (0x188), byte 0: CAN_LEFT_SIGNAL 1, CAN_RIGHT_SIGNAL 2
    DEFAULT_DOOR_ID   411 (0x19B), byte 2: CAN_DOOR1..4_LOCK 1 2 4 8, a set bit means locked
These are plain unauthenticated frames for a display. They are not on the gateway's allow-list,
so they stay on the chassis segment (and show up there as dropped unlisted IDs).
"""

import os
import time
from collections.abc import Callable

from cabinguard.protocol.bus import backend
from cabinguard.vehicle.vehicle_model import VehicleModel

SPEED_ID = 0x244
SIGNAL_ID = 0x188
DOOR_ID = 0x19B
_LEFT, _RIGHT = 1, 2
_ALL_DOORS_LOCKED = 0x0F
PERIOD_S = 0.1
BLINK_S = 0.4


def enabled() -> bool:
    return backend() == "socketcan" and os.environ.get("CABINGUARD_ICSIM") == "1"


class IcsimMirror:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._start = clock()
        self._next = self._start

    def poll(self, model: VehicleModel) -> list[tuple[int, bytes]]:
        """The three ICSim frames when they are due (10 Hz), otherwise nothing."""
        now = self._clock()
        if now < self._next - 1e-6:
            return []
        self._next = max(self._next + PERIOD_S, now)
        speed = min(round(model.speed_kmh * 100), 0xFFFF)
        blink_on = int((now - self._start) / BLINK_S) % 2 == 0
        signals = (_LEFT | _RIGHT) if model.hazards_on and blink_on else 0
        doors = 0 if model.doors_unlocked else _ALL_DOORS_LOCKED
        return [
            (SPEED_ID, bytes(3) + speed.to_bytes(2, "big")),
            (SIGNAL_ID, bytes([signals, 0, 0, 0])),
            (DOOR_ID, bytes([0, 0, doors, 0, 0, 0])),
        ]
