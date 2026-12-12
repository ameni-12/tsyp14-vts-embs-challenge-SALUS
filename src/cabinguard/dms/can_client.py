"""The DMS end of the secured link.

Out:  0x1A0 status (the heartbeat, one per tick), 0x0F0 stop request with a one-use permit,
      0x1A1 sealed emergency report.
In:   0x0F1 ECU answers and 0x2A0 mirrored vehicle state, both opened through `Receiver`;
      anything that fails authentication, freshness or decoding is counted and dropped.

The client holds no decision logic: the caller tells it the current state once per period
(`tick`) and reads what arrived (`poll`).

Restarts. The ECU remembers the last DMS trip on disk and, after its own restart, refuses
everything up to that trip. The client notices such a restart because the trip of the 0x2A0
vehicle-state stream rises, and answers by taking a new trip for its senders. The other direction is looser:
the client remembers the vehicle side's trip and refuses older trips after a DMS restart, but
it still accepts the current one, so a running vehicle side needs no restart.
"""

from collections import Counter
from collections.abc import Callable
from pathlib import Path

import can

from cabinguard.protocol import keys
from cabinguard.protocol.bus import to_message
from cabinguard.protocol.ids import (
    DECEL_CAP_DMS2,
    NONCE_LIFETIME_S,
    AckStatus,
    CanId,
    RequestType,
    SystemState,
)
from cabinguard.protocol.messages import DmsStatus, MrmAck, MrmRequest, VehState
from cabinguard.protocol.permit import derive_permit
from cabinguard.protocol.sealed import EmergencyInfo, seal
from cabinguard.protocol.secure_frame import FrameError, Freshness, Receiver, Sender

TRIP_NAME = "dms"
_RX_NAMES = {CanId.MRM_ACK: "dms-ack", CanId.VEH_STATE: "dms-vehicle-state"}
EMERGENCY_REPEATS = 3  # the same sealed report, one frame per status period
_ACCEL_INHIBIT = True
_NONCE_STATES = frozenset({SystemState.VERIFICATION, SystemState.MRM_REQUESTED})
_DECODERS = {CanId.MRM_ACK: MrmAck.unpack, CanId.VEH_STATE: VehState.unpack}


class CanClient:
    def __init__(self, bus: can.BusABC, *, can_key: bytes, psap_key: bytes, trip: int,
                 clock: Callable[[], float], directory: Path | None = None) -> None:
        if len(can_key) != 16:
            raise ValueError("the CAN key must be 16 bytes")
        if len(psap_key) != 32:
            raise ValueError("the emergency-centre key must be 32 bytes")
        self._bus = bus
        self._can_key = can_key
        self._psap_key = psap_key
        self._clock = clock
        self._directory = directory  # None: nothing is remembered across restarts
        self._peer_restarted = False
        self.trip = trip
        self._new_senders()
        self._receivers = {can_id: self._receiver(can_id) for can_id in _DECODERS}
        self._nonce: tuple[int, float] | None = None
        self._emergency: tuple[bytes, int] | None = None
        self.rejected: Counter[str] = Counter()
        self.send_errors = 0

    @classmethod
    def open(cls, bus: can.BusABC, clock: Callable[[], float],
             directory: Path | None = None) -> "CanClient":
        """Load (or create on first use) the keys and take a fresh trip number."""
        directory = directory or keys.state_dir()
        return cls(bus,
                   can_key=keys.load_or_create_key(directory / keys.CAN_KEY_NAME, length=16),
                   psap_key=keys.load_or_create_key(directory / keys.PSAP_KEY_NAME, length=32),
                   trip=keys.next_trip(TRIP_NAME, directory), clock=clock, directory=directory)

    def _new_senders(self) -> None:
        self._status = Sender(self._can_key, CanId.DMS_STATUS, trip=self.trip)
        self._request = Sender(self._can_key, CanId.MRM_REQUEST, trip=self.trip)

    def _receiver(self, can_id: int) -> Receiver:
        if self._directory is None:
            return Receiver(self._can_key, can_id)
        name, directory = _RX_NAMES[can_id], self._directory

        def on_new_trip(trip: int) -> None:
            keys.save_rx_trip(name, trip, directory)
            # Only the vehicle-state stream signals a restart: it never stops, so the new trip
            # is taken while nothing is going on, not in the middle of a handshake.
            self._peer_restarted |= can_id == CanId.VEH_STATE

        return Receiver(self._can_key, can_id, on_new_trip=on_new_trip,
                        last=Freshness(keys.load_rx_trip(name, directory), 0))

    @property
    def has_nonce(self) -> bool:
        return self._nonce is not None and self._clock() - self._nonce[1] <= NONCE_LIFETIME_S

    def poll(self) -> list[MrmAck | VehState]:
        """Everything authentic that arrived since the last call, oldest first."""
        out: list[MrmAck | VehState] = []
        while (message := self._bus.recv(0)) is not None:
            receiver = self._receivers.get(message.arbitration_id)
            if receiver is None:
                continue
            try:
                payload = receiver.open(bytes(message.data))
            except FrameError as error:
                self.rejected[error.reason.value] += 1
                continue
            try:
                decoded = _DECODERS[message.arbitration_id](payload)
            except ValueError:
                self.rejected["payload"] += 1
                continue
            if isinstance(decoded, MrmAck) and decoded.status is AckStatus.NONCE_ISSUED:
                self._note_nonce(decoded.nonce)
            out.append(decoded)
        if self._peer_restarted:  # the ECU has forgotten this trip or refuses it: start a new one
            self._peer_restarted = False
            self.trip = keys.next_trip(TRIP_NAME, self._directory)
            self._new_senders()
        return out

    def _note_nonce(self, nonce: int) -> None:
        """The ECU repeats its nonce at 10 Hz: the lifetime runs from the first sighting."""
        if self._nonce is None or self._nonce[0] != nonce:
            self._nonce = (nonce, self._clock())

    def tick(self, status: DmsStatus) -> None:
        """One status period: the heartbeat, the stop request while one is open, and any
        emergency-report repeat still owed."""
        self._send(CanId.DMS_STATUS, self._status.seal(status.pack()))
        if status.state not in _NONCE_STATES:
            self._nonce = None
        elif status.state is SystemState.MRM_REQUESTED and self.has_nonce:
            self._send(CanId.MRM_REQUEST, self._request.seal(self._stop_request().pack()))
        if self._emergency is not None:
            blob, left = self._emergency
            self._send(CanId.EMERGENCY_INFO, blob)
            self._emergency = (blob, left - 1) if left > 1 else None

    def send_emergency(self, info: EmergencyInfo) -> bytes:
        """Seal the report for the emergency centre and send it; `tick` sends the repeats."""
        blob = seal(self._psap_key, info)
        self._send(CanId.EMERGENCY_INFO, blob)
        self._emergency = (blob, EMERGENCY_REPEATS - 1) if EMERGENCY_REPEATS > 1 else None
        return blob

    def _stop_request(self) -> MrmRequest:
        assert self._nonce is not None
        permit = derive_permit(self._can_key, nonce=self._nonce[0],
                               request_type=RequestType.MRM_STOP,
                               decel_limit_dms2=DECEL_CAP_DMS2, accel_inhibit=_ACCEL_INHIBIT)
        return MrmRequest(RequestType.MRM_STOP, DECEL_CAP_DMS2, _ACCEL_INHIBIT, permit)

    def _send(self, can_id: int, data: bytes) -> None:
        try:
            self._bus.send(to_message(can_id, data))
        except can.CanError:
            self.send_errors += 1
