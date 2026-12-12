"""A small ADAS ECU for the DMS tests, built only from the protocol layer.

It follows the handshake in the shared brief: it watches the authenticated 0x1A0 status on its
own clock, issues a nonce when it first sees VERIFICATION, and answers a 0x0F0 request only
after checking the sequence, the nonce, the permit, the deceleration cap and driver input.
It also plays the vehicle (0x2A0) and the emergency centre's ear (0x1A1).
"""

import secrets
from collections.abc import Callable

from cabinguard.protocol import keys
from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import (
    ALERT_S,
    DECEL_CAP_DMS2,
    FAILURE_WINDOW_S,
    MAX_FAILURES,
    NONCE_LIFETIME_S,
    VERIFICATION_S,
    AckStatus,
    CanId,
    MrmStatus,
    ReasonCode,
    RequestType,
    SystemState,
)
from cabinguard.protocol.messages import DmsStatus, MrmAck, MrmRequest, VehState
from cabinguard.protocol.permit import check_permit
from cabinguard.protocol.secure_frame import FrameError, Receiver, Sender

_TOLERANCE_S = 1e-6


class FakeEcu:
    def __init__(self, clock: Callable[[], float], *, stop_after_s: float = 0.5,
                 speed_kmh: float = 90.0) -> None:
        self._clock = clock
        self.can_key = keys.load_or_create_key(keys.state_dir() / keys.CAN_KEY_NAME, length=16)
        self.bus = open_bus(Segment.DMS)
        trip = keys.next_trip("fake-ecu")
        self._rx_status = Receiver(self.can_key, CanId.DMS_STATUS)
        self._rx_request = Receiver(self.can_key, CanId.MRM_REQUEST)
        self._tx_ack = Sender(self.can_key, CanId.MRM_ACK, trip=trip)
        self._tx_veh = Sender(self.can_key, CanId.VEH_STATE, trip=trip)
        self._stop_after_s = stop_after_s
        # What the tests may set.
        self.vehicle = VehState(speed_kmh, 0.0, 20, 0, 0)
        self.send_vehicle_state = True
        self.driver_input = False
        self.force_reject: ReasonCode | None = None
        # What the tests may read.
        self.statuses: list[tuple[float, DmsStatus]] = []
        self.requests: list[MrmRequest] = []
        self.emergency: list[bytes] = []
        self.bad_frames = 0
        self.status = AckStatus.IDLE
        self.reason = ReasonCode.OK
        self.mrm = MrmStatus.NONE
        self.nonce = 0
        self._nonce_t: float | None = None
        self._nonce_used = False
        self._alert_t: float | None = None
        self._verification_t: float | None = None
        self._accepted_t: float | None = None
        self._failures: list[float] = []
        self.last_ack_frame: bytes | None = None

    def close(self) -> None:
        self.bus.shutdown()

    def cancel(self) -> None:
        """The wired cancel input at the ECU."""
        self.mrm = MrmStatus.CANCELLED

    def reset(self) -> None:
        """The vehicle is restarted after a stop: the ECU announces IDLE once."""
        self.status, self.reason, self.mrm = AckStatus.IDLE, ReasonCode.OK, MrmStatus.NONE
        self._send_ack()

    def step(self) -> None:
        """Read everything on the bus, advance the manoeuvre, send this period's frames."""
        while (message := self.bus.recv(0)) is not None:
            self._on_frame(message.arbitration_id, bytes(message.data))
        now = self._clock()
        if (self.mrm is MrmStatus.DECELERATING and self._accepted_t is not None
                and now - self._accepted_t >= self._stop_after_s):
            self.mrm = MrmStatus.STOPPED
            self.vehicle = VehState(0.0, 0.0, 0, 100, 0)
        if self.send_vehicle_state:
            self.bus.send(to_message(CanId.VEH_STATE, self._tx_veh.seal(self.vehicle.pack())))
        if self.status is not AckStatus.IDLE:
            self._send_ack()

    def _send_ack(self) -> None:
        ack = MrmAck(self.status, self.reason, self.mrm, self.nonce)
        self.last_ack_frame = self._tx_ack.seal(ack.pack())
        self.bus.send(to_message(CanId.MRM_ACK, self.last_ack_frame))

    def _on_frame(self, can_id: int, data: bytes) -> None:
        try:
            if can_id == CanId.DMS_STATUS:
                self._on_status(DmsStatus.unpack(self._rx_status.open(data)))
            elif can_id == CanId.MRM_REQUEST:
                self._on_request(MrmRequest.unpack(self._rx_request.open(data)))
            elif can_id == CanId.EMERGENCY_INFO:
                self.emergency.append(data)
        except (FrameError, ValueError):
            self.bad_frames += 1

    def _on_status(self, status: DmsStatus) -> None:
        now = self._clock()
        self.statuses.append((now, status))
        if status.state is SystemState.ALERT:
            if self._alert_t is None:
                self._alert_t = now
        elif status.state is SystemState.VERIFICATION:
            if self._verification_t is None:
                self._verification_t = now
                self.nonce = secrets.randbits(32)
                self._nonce_t = now
                self._nonce_used = False
                self.status, self.reason = AckStatus.NONCE_ISSUED, ReasonCode.OK
                self.mrm = MrmStatus.NONE
        elif status.state in (SystemState.MONITORING, SystemState.SUSPECT, SystemState.DEGRADED):
            self._alert_t = self._verification_t = None

    def _on_request(self, request: MrmRequest) -> None:
        self.requests.append(request)
        if self.status in (AckStatus.ACCEPTED, AckStatus.REJECTED, AckStatus.DISTRUSTED):
            return  # already answered: the answer keeps being repeated
        now = self._clock()
        self._failures = [t for t in self._failures if now - t < FAILURE_WINDOW_S]
        if len(self._failures) >= MAX_FAILURES:
            self.status, self.reason = AckStatus.DISTRUSTED, ReasonCode.DISTRUSTED
            return
        reason = self._judge(request, now)
        if reason is ReasonCode.OK:
            self._nonce_used = True
            self._accepted_t = now
            self.status, self.reason, self.mrm = (AckStatus.ACCEPTED, ReasonCode.OK,
                                                  MrmStatus.DECELERATING)
            return
        self._failures.append(now)
        distrusted = len(self._failures) >= MAX_FAILURES
        self.status = AckStatus.DISTRUSTED if distrusted else AckStatus.REJECTED
        self.reason = ReasonCode.DISTRUSTED if distrusted else reason

    def _judge(self, request: MrmRequest, now: float) -> ReasonCode:
        if self.force_reject is not None:
            return self.force_reject
        if (self._alert_t is None or self._verification_t is None
                or self._verification_t - self._alert_t < ALERT_S - _TOLERANCE_S
                or now - self._verification_t < VERIFICATION_S - _TOLERANCE_S):
            return ReasonCode.SEQUENCE_NOT_OBSERVED
        if (self._nonce_t is None or self._nonce_used
                or now - self._nonce_t > NONCE_LIFETIME_S):
            return ReasonCode.NONCE_EXPIRED
        if request.request_type is not RequestType.MRM_STOP or not check_permit(
                self.can_key, request.permit, nonce=self.nonce,
                request_type=request.request_type,
                decel_limit_dms2=request.decel_limit_dms2, accel_inhibit=request.accel_inhibit):
            return ReasonCode.BAD_PERMIT
        if request.decel_limit_dms2 > DECEL_CAP_DMS2:
            return ReasonCode.DECEL_LIMIT
        if self.driver_input:
            return ReasonCode.DRIVER_INPUT
        return ReasonCode.OK
