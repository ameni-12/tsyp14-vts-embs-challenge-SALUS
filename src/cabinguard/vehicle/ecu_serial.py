"""The ECU on its own board (firmware/ecu), reached over USB serial.

SerialEcu stands where AdasEcu stands in the vehicle node, but it decides nothing. It forwards
the two DMS messages from the chassis bus to the board, hands the board's acknowledgements back
to the bus, and passes the board's brake command to the simulated car. It holds no key: the
frames stay sealed end to end between the DMS and the board, and the bridge knows only the
three-byte check value that tells whether the board holds the right key.

What the laptop can and cannot do to the board:
  - it can withhold frames, which the board treats like a silent DMS: status LED on, no braking;
  - it cannot forge a request (no key), replay one (the board keeps its own freshness state),
    or press cancel: the cancel button is a pin on the board and the `cancel` argument of
    on_vehicle is dropped here, never sent;
  - a board that falls silent for 300 ms stops being obeyed: no stale brake command is kept.
"""

import logging
import math
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

import can

from cabinguard.boards.link import (
    Board,
    Decoder,
    Fault,
    Info,
    Msg,
    PortError,
    Refused,
    SerialPort,
    ecu_key_check,
)
from cabinguard.protocol.bus import is_plain_data_frame
from cabinguard.protocol.ids import DECEL_CAP_DMS2, CanId, MrmStatus, ReasonCode
from cabinguard.protocol.keys import load_rx_trip, next_trip, save_rx_trip
from cabinguard.protocol.secure_frame import FRAME_LEN
from cabinguard.vehicle.ecu import Frame, StopCommand
from cabinguard.vehicle.vehicle_model import MAX_SPEED_KMH, MAX_STEERING_DEG

log = logging.getLogger(__name__)

BOARD_TIMEOUT_S = 0.3  # the board reports its state every 20 ms
HELLO_PERIOD_S = 0.5
START_RETRY_S = 0.2
REOPEN_S = 1.0
VEHICLE_PERIOD_S = 0.02
MAX_CAN_DATA = 64
MAX_TRIP_CATCH_UP = 64
STATUS_RX, REQUEST_RX = "ecu-status", "ecu-request"  # the Python ECU's receiver names
_FORWARDED = frozenset({int(CanId.DMS_STATUS), int(CanId.MRM_REQUEST)})
_COUNT_NAMES = [reason.name for reason in ReasonCode] + [
    "status_bad_tag", "status_stale", "status_malformed", "frame_type", "dms_lost", "cancelled"]
_STOP, _CANCEL, _DMS_LOST, _DISTRUSTED, _DMS_SEEN = 1, 2, 4, 8, 16
_IDLE = StopCommand(False, 0.0)


class SerialEcu:
    def __init__(self, open_port: Callable[[], SerialPort], *, key_check: bytes,
                 next_ack_trip: Callable[[], int],
                 rx_floor: Callable[[str], int] = lambda name: 0,
                 save_rx_floor: Callable[[str, int], None] = lambda name, trip: None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._open_port = open_port
        self._key_check = bytes(key_check)
        self._next_ack_trip = next_ack_trip
        self._rx_floor = rx_floor
        self._save_rx_floor = save_rx_floor
        self._clock = clock
        self._port: SerialPort | None = None
        self._decoder = Decoder()
        self._next_open = self._next_hello = self._next_vehicle = clock()
        self._ack_trip: int | None = None  # the trip the board runs, or was last asked to run
        self._last_start: tuple[int, float] | None = None
        self._last_state = 0.0
        self._saved_floors: dict[str, int] = {}
        self._board_counts: Counter[str] = Counter()
        self._local_counts: Counter[str] = Counter()
        self.ready = False
        self.problem: str | None = None
        self._reset_state()

    def _reset_state(self) -> None:
        self._stop = False
        self._decel_dms2 = 0
        self.cancel_pressed = False
        self.mrm_status = MrmStatus.NONE
        self.distrusted = False
        self.dms_lost = False
        self.dms_seen = False
        self.failure_count = 0

    # --- what the vehicle node reads -----------------------------------------------------------

    @property
    def command(self) -> StopCommand:
        """The board's brake command, or none. Nothing in this class can create one."""
        if not (self.ready and self._stop):
            return _IDLE
        return StopCommand(True, min(self._decel_dms2, DECEL_CAP_DMS2) / 10)

    @property
    def counts(self) -> Counter[str]:
        return self._board_counts + self._local_counts

    def board_status(self) -> dict[str, Any]:
        return {"ready": self.ready, "problem": self.problem, "ack_trip": self._ack_trip}

    # --- towards the board ---------------------------------------------------------------------

    def on_message(self, msg: can.Message) -> list[Frame]:
        if msg.arbitration_id not in _FORWARDED:
            return []
        if not is_plain_data_frame(msg):
            self._local_counts["frame_type"] += 1
            return []
        data = bytes(msg.data)
        if self.ready and len(data) <= MAX_CAN_DATA:
            self._send(Msg.CAN_IN, msg.arbitration_id.to_bytes(2, "big") + data)
        return []

    def on_vehicle(self, *, speed_kmh: float, accel_pct: int, brake_pct: int,
                   steering_deg: float, cancel: bool) -> list[Frame]:
        """Speed and the driver's pedals and steering go to the board. `cancel` does not: the
        board reads its own button."""
        del cancel
        now = self._clock()
        values = (speed_kmh, accel_pct, brake_pct, steering_deg)
        if not self.ready or now < self._next_vehicle or not all(map(math.isfinite, values)):
            return []
        self._next_vehicle = now + VEHICLE_PERIOD_S
        speed = round(100 * min(max(speed_kmh, 0.0), MAX_SPEED_KMH))
        steering = round(10 * min(max(steering_deg, -MAX_STEERING_DEG), MAX_STEERING_DEG))
        pedals = bytes(min(max(int(pct), 0), 100) for pct in (accel_pct, brake_pct))
        self._send(Msg.VEHICLE, speed.to_bytes(2, "big") + steering.to_bytes(2, "big", signed=True)
                   + pedals)
        return []

    def _send(self, msg: Msg, body: bytes = b"") -> None:
        if self._port is None:
            return
        try:
            if not self._port.send(bytes([msg]) + body):
                self._local_counts["tx_dropped"] += 1
        except PortError as exc:
            self._lose_port(str(exc))

    # --- from the board ------------------------------------------------------------------------

    def tick(self) -> list[Frame]:
        now = self._clock()
        frames: list[Frame] = []
        if self._port is None and now >= self._next_open:
            self._next_open = now + REOPEN_S
            try:
                self._port = self._open_port()
                self._decoder = Decoder()
                self._next_hello = now
            except PortError as exc:
                self._set_problem(str(exc))
        if self._port is not None:
            try:
                data = self._port.read()
            except PortError as exc:
                self._lose_port(str(exc))
                data = b""
            for packet in self._decoder.feed(data):
                self._on_packet(packet, now, frames)
        if self.ready and now - self._last_state > BOARD_TIMEOUT_S:
            self._local_counts["board_lost"] += 1
            self._not_ready("the ECU board is silent")
        if not self.ready and self._port is not None and now >= self._next_hello:
            self._next_hello = now + HELLO_PERIOD_S
            self._send(Msg.HELLO)
        return frames

    def _on_packet(self, packet: bytes, now: float, frames: list[Frame]) -> None:
        kind, body = packet[0], packet[1:]
        if kind == Msg.INFO:
            try:
                self._on_info(Info.parse(body), now)
            except ValueError as exc:
                self._local_counts["board_bad_packet"] += 1
                self._not_ready(f"the board sent an INFO this bridge cannot read: {exc}")
        elif not self.ready:
            return
        elif kind == Msg.CAN_OUT:
            # Whatever the board runs, the only thing it can put on the bus is an MRM_ACK.
            if len(body) == 2 + FRAME_LEN and int.from_bytes(body[:2], "big") == CanId.MRM_ACK:
                frames.append((int(CanId.MRM_ACK), body[2:]))
            else:
                self._local_counts["board_bad_packet"] += 1
        elif kind == Msg.STATE:
            self._on_state(body, now)
        elif kind == Msg.COUNTS and len(body) == 2 * len(_COUNT_NAMES):
            self._board_counts = Counter({
                name: int.from_bytes(body[2 * i:2 * i + 2], "big")
                for i, name in enumerate(_COUNT_NAMES)})

    def _on_state(self, body: bytes, now: float) -> None:
        stopping = (MrmStatus.DECELERATING, MrmStatus.STOPPED)
        if (len(body) != 4 or body[0] & ~0x1F or body[2] > MrmStatus.CANCELLED
                or bool(body[0] & _STOP) != (body[2] in stopping)):
            self._local_counts["board_bad_packet"] += 1
            return
        self._last_state = now
        self._stop = bool(body[0] & _STOP)
        self._decel_dms2 = body[1]
        self.cancel_pressed = bool(body[0] & _CANCEL)
        self.dms_lost = bool(body[0] & _DMS_LOST)
        self.distrusted = bool(body[0] & _DISTRUSTED)
        self.dms_seen = bool(body[0] & _DMS_SEEN)
        self.mrm_status = MrmStatus(body[2])
        self.failure_count = body[3]

    def _on_info(self, info: Info, now: float) -> None:
        if info.board is not Board.ECU:
            return self._not_ready("this is the sensor board, not the ECU board")
        if info.fault is not Fault.NONE:
            return self._not_ready(f"the ECU board reports a fault: {info.fault.name}")
        if not info.provisioned:
            return self._not_ready("the ECU board holds no bus key: provision it with "
                                   "python -m cabinguard.boards provision ecu --port PORT")
        if info.key_check != self._key_check:
            return self._not_ready("the ECU board holds a different bus key than this laptop: "
                                   "provision it again (hold BOOT when asked)")
        if info.running and (info.ack_trip == self._ack_trip or info.refused is Refused.RUNNING):
            # Ours, or one that will not be restarted because it is stopping the car or has
            # locked the DMS out: either way it is the ECU, and it is joined as it is.
            self._ack_trip = info.ack_trip
            self._remember_floors(info)
            if not self.ready:
                self.ready, self._last_state = True, now
                self._set_problem(None)
                log.info("ECU board running on ack trip %d", info.ack_trip)
            return None
        self._not_ready(self.problem)  # it rebooted or runs another trip: start it afresh
        if self._ack_trip is None:
            self._ack_trip = self._next_ack_trip()
        behind = info.ack_trip - self._ack_trip
        if behind >= MAX_TRIP_CATCH_UP:
            return self._not_ready(
                f"the ECU board has used ack trips up to {info.ack_trip}, this laptop only up "
                f"to {self._ack_trip}: its state directory was reset. Provision the board with "
                "a new key to start both afresh")
        for _ in range(behind + 1):  # the board answers only on a trip above its own
            self._ack_trip = self._next_ack_trip()
        if self._last_start is None or self._last_start[0] != self._ack_trip or (
                now - self._last_start[1] >= START_RETRY_S):
            self._last_start = (self._ack_trip, now)
            floors = (self._rx_floor(STATUS_RX), self._rx_floor(REQUEST_RX))
            self._send(Msg.START, b"".join(n.to_bytes(2, "big") for n in (self._ack_trip, *floors)))
        return None

    def _remember_floors(self, info: Info) -> None:
        for name, trip in ((STATUS_RX, info.status_trip), (REQUEST_RX, info.request_trip)):
            if trip > 0 and self._saved_floors.get(name) != trip:
                self._saved_floors[name] = trip
                self._save_rx_floor(name, trip)

    # --- trouble -------------------------------------------------------------------------------

    def _not_ready(self, problem: str | None) -> None:
        self.ready = False
        self._stop = False  # a later brake command must come from a fresh report
        self._set_problem(problem)

    def _lose_port(self, problem: str) -> None:
        if self._port is not None:
            self._port.close()
        self._port = None
        self._next_open = self._clock() + REOPEN_S
        self._not_ready(f"serial port lost: {problem}")

    def close(self) -> None:
        """Give the port back. The bridge does not reopen it."""
        if self._port is not None:
            self._port.close()
        self._port = None
        self._next_open = math.inf
        self._not_ready("closed")

    def _set_problem(self, problem: str | None) -> None:
        if problem is not None and problem != self.problem:
            log.warning("ECU board: %s", problem)
        self.problem = problem


def connect(path: str, key: bytes, *, clock: Callable[[], float] = time.monotonic) -> SerialEcu:
    """The bridge for the board on `path`, with trips kept in the state directory. The key is
    used here to derive its check value and goes no further."""
    def save(name: str, trip: int) -> None:
        if trip > load_rx_trip(name):
            save_rx_trip(name, trip)

    return SerialEcu(lambda: SerialPort.open(path), key_check=ecu_key_check(key),
                     next_ack_trip=lambda: next_trip("ecu-ack"), rx_floor=load_rx_trip,
                     save_rx_floor=save, clock=clock)
