import pytest

from cabinguard.protocol.ids import (
    AckStatus,
    Family,
    MrmStatus,
    ReasonCode,
    RequestType,
    SystemState,
)
from cabinguard.protocol.messages import (
    PAYLOAD_LEN,
    DmsStatus,
    MrmAck,
    MrmRequest,
    VehState,
)


def test_dms_status_round_trips_through_seven_bytes():
    status = DmsStatus(
        state=SystemState.VERIFICATION,
        confidence_pct=73,
        healthy=frozenset({Family.CARDIAC, Family.MOTION}),
        fault=0,
    )
    raw = status.pack()
    assert len(raw) == PAYLOAD_LEN
    assert DmsStatus.unpack(raw) == status


def test_dms_status_carries_no_event_class_field():
    assert not any("class" in name for name in DmsStatus.__dataclass_fields__)


def test_dms_status_rejects_confidence_above_100():
    with pytest.raises(ValueError):
        DmsStatus(SystemState.MONITORING, 101, frozenset(), 0).pack()


def test_dms_status_unpack_rejects_unknown_state():
    raw = bytes([0xEE, 0, 0, 0, 0, 0, 0])
    with pytest.raises(ValueError):
        DmsStatus.unpack(raw)


def test_mrm_request_round_trips():
    req = MrmRequest(RequestType.MRM_STOP, decel_limit_dms2=25, accel_inhibit=True, permit=0xDEADBEEF)
    raw = req.pack()
    assert len(raw) == PAYLOAD_LEN
    assert MrmRequest.unpack(raw) == req


def test_mrm_request_rejects_permit_wider_than_32_bits():
    with pytest.raises(ValueError):
        MrmRequest(RequestType.MRM_STOP, 25, True, permit=1 << 32).pack()


def test_mrm_ack_round_trips():
    ack = MrmAck(AckStatus.REJECTED, ReasonCode.BAD_PERMIT, MrmStatus.NONE, nonce=0x01020304)
    assert MrmAck.unpack(ack.pack()) == ack


def test_veh_state_round_trips_with_scaling():
    veh = VehState(speed_kmh=50.25, steering_deg=-12.5, accel_pct=30, brake_pct=0, flags=0b001)
    out = VehState.unpack(veh.pack())
    assert out.speed_kmh == pytest.approx(50.25)
    assert out.steering_deg == pytest.approx(-12.5)
    assert (out.accel_pct, out.brake_pct, out.flags) == (30, 0, 0b001)


def test_veh_state_rejects_negative_speed():
    with pytest.raises(ValueError):
        VehState(-1.0, 0.0, 0, 0, 0).pack()


@pytest.mark.parametrize("cls", [DmsStatus, MrmRequest, MrmAck, VehState])
def test_unpack_rejects_wrong_length(cls):
    with pytest.raises(ValueError):
        cls.unpack(b"\x00" * (PAYLOAD_LEN - 1))
