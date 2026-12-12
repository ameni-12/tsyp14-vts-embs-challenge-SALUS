"""Test doubles for the vehicle side: a clock the test moves and a DMS built from the protocol layer."""

from cabinguard.protocol.ids import DECEL_CAP_DMS2, CanId, Family, RequestType, SystemState
from cabinguard.protocol.messages import DmsStatus, MrmAck, MrmRequest, VehState
from cabinguard.protocol.permit import derive_permit
from cabinguard.protocol.secure_frame import Receiver, Sender

KEY = bytes(range(16))
OTHER_KEY = bytes(range(1, 17))


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeDms:
    """Just enough of a DMS to speak the handshake: seals 0x1A0 and 0x0F0, opens 0x0F1 and 0x2A0."""

    def __init__(self, key: bytes = KEY, *, trip: int = 1) -> None:
        self.key = key
        self._status = Sender(key, CanId.DMS_STATUS, trip=trip)
        self._request = Sender(key, CanId.MRM_REQUEST, trip=trip)
        self._acks = Receiver(key, CanId.MRM_ACK)
        self._veh = Receiver(key, CanId.VEH_STATE)

    def status(self, state: SystemState, confidence_pct: int = 90) -> bytes:
        return self._status.seal(DmsStatus(state, confidence_pct, frozenset(Family), 0).pack())

    def request(self, nonce: int, *, decel: int = DECEL_CAP_DMS2, inhibit: bool = True,
                permit: int | None = None,
                request_type: RequestType = RequestType.MRM_STOP) -> bytes:
        if permit is None:
            permit = derive_permit(self.key, nonce=nonce, request_type=request_type,
                                   decel_limit_dms2=decel, accel_inhibit=inhibit)
        return self._request.seal(MrmRequest(request_type, decel, inhibit, permit).pack())

    def open_ack(self, frame: bytes) -> MrmAck:
        return MrmAck.unpack(self._acks.open(frame))

    def open_veh(self, frame: bytes) -> VehState:
        return VehState.unpack(self._veh.open(frame))
