"""One ECU, one fake DMS and one clock: the bench the ECU tests share."""


from vehicle_fakes import KEY, FakeClock, FakeDms

from cabinguard.protocol.ids import (
    ALERT_S,
    STATUS_PERIOD_S,
    VERIFICATION_S,
    AckStatus,
    CanId,
    ReasonCode,
    SystemState,
)
from cabinguard.protocol.messages import MrmAck
from cabinguard.vehicle.ecu import AdasEcu

S = SystemState


class Rig:
    """One ECU, one fake DMS, one clock. Statuses go out every 100 ms as on the real link."""

    def __init__(self) -> None:
        self.clock = FakeClock()
        self.dms = FakeDms()
        self.ecu = AdasEcu(KEY, trip=1, clock=self.clock)
        self.acks: list[MrmAck] = []
        self.wire: list[tuple[int, bytes]] = []  # every frame the DMS sent, for replay tests

    def collect(self, frames) -> None:
        for can_id, data in frames:
            assert can_id == CanId.MRM_ACK
            self.acks.append(self.dms.open_ack(data))

    def send(self, can_id: int, frame: bytes) -> None:
        self.wire.append((can_id, frame))
        self.collect(self.ecu.on_frame(can_id, frame))

    def wait(self, seconds: float) -> None:
        for _ in range(round(seconds / 0.05)):
            self.clock.advance(0.05)
            self.collect(self.ecu.tick())

    def hold(self, state: SystemState, seconds: float) -> None:
        for _ in range(round(seconds / STATUS_PERIOD_S)):
            self.send(CanId.DMS_STATUS, self.dms.status(state))
            self.wait(STATUS_PERIOD_S)

    def warn(self, *, alert_s: float = ALERT_S, verification_s: float = VERIFICATION_S) -> int:
        """Run the driver warning as an honest DMS does and return the nonce the ECU issued."""
        self.hold(S.MONITORING, 0.3)
        self.hold(S.ALERT, alert_s)
        self.hold(S.VERIFICATION, verification_s)
        return self.nonce()

    def nonce(self) -> int:
        issued = [a for a in self.acks if a.status is AckStatus.NONCE_ISSUED]
        assert issued, "the ECU issued no nonce"
        return issued[-1].nonce

    def request(self, nonce: int, **kwargs) -> MrmAck:
        return self.send_request(self.dms.request(nonce, **kwargs))

    def send_request(self, frame: bytes) -> MrmAck:
        before = len(self.acks)
        self.send(CanId.MRM_REQUEST, frame)
        assert len(self.acks) == before + 1, "every request gets exactly one answer"
        return self.acks[-1]

    def accepted_stop(self) -> int:
        nonce = self.warn()
        assert self.request(nonce).status is AckStatus.ACCEPTED
        return nonce


def rejected(ack: MrmAck, reason: ReasonCode) -> bool:
    return ack.status is AckStatus.REJECTED and ack.reason is reason


def drive(rig: Rig, seconds: float, **inputs) -> None:
    sample = {"speed_kmh": 60.0, "accel_pct": 20, "brake_pct": 0, "steering_deg": 0.0,
              "cancel": False, **inputs}
    for _ in range(round(seconds / 0.05)):
        rig.collect(rig.ecu.on_vehicle(**sample))
        rig.clock.advance(0.05)
