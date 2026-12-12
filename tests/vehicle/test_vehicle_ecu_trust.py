"""The ADAS ECU under attack: lockout accounting, lookalike frames, replay after a restart."""

import secrets

import can
import pytest
from vehicle_ecu_rig import Rig, drive, rejected
from vehicle_fakes import KEY, FakeDms

from cabinguard.protocol.ids import (
    ALERT_S,
    DECEL_CAP_DMS2,
    FAILURE_WINDOW_S,
    NONCE_LIFETIME_S,
    STATUS_PERIOD_S,
    VERIFICATION_S,
    AckStatus,
    CanId,
    MrmStatus,
    ReasonCode,
    SystemState,
)
from cabinguard.protocol.secure_frame import Receiver, resume_after
from cabinguard.vehicle.ecu import AdasEcu

S = SystemState


# --- distrust ----------------------------------------------------------------------------------
# Only requests that passed tag and freshness count: they came from a holder of the key.


def forged_request(rig: Rig) -> bytes:
    frame = bytearray(rig.dms.request(1))
    frame[-2] ^= 0x80
    return bytes(frame)


def forged_status(rig: Rig) -> bytes:
    frame = bytearray(rig.dms.status(S.MONITORING))
    frame[-1] ^= 0xFF
    return bytes(frame)


def test_many_bad_tag_frames_do_not_lock_out_and_a_genuine_stop_is_still_accepted():
    rig = Rig()
    rig.hold(S.MONITORING, 0.2)
    for _ in range(50):
        assert rejected(rig.send_request(forged_request(rig)), ReasonCode.BAD_TAG)
        rig.collect(rig.ecu.on_frame(CanId.DMS_STATUS, forged_status(rig)))
        rig.collect(rig.ecu.on_frame(CanId.MRM_REQUEST, bytes(20)))
        rig.collect(rig.ecu.on_frame(CanId.MRM_REQUEST, b"\x00" * 7))
    assert not rig.ecu.distrusted
    assert rig.ecu.failure_count == 0
    ack = rig.request(rig.warn())
    assert (ack.status, ack.reason) == (AckStatus.ACCEPTED, ReasonCode.OK)
    assert rig.ecu.command.active


def test_many_replayed_frames_do_not_lock_out():
    rig = Rig()
    rig.accepted_stop()
    recorded = list(rig.wire)
    rig.collect(rig.ecu.on_vehicle(speed_kmh=40.0, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=True))
    for _ in range(5):
        for can_id, frame in recorded:
            rig.collect(rig.ecu.on_frame(can_id, frame))
    assert not rig.ecu.distrusted
    assert rig.ecu.failure_count == 0


def test_tag_and_stale_rejects_are_tallied_separately_for_the_benchmark():
    rig = Rig()
    rig.hold(S.MONITORING, 0.2)
    replayed_status = rig.wire[-1][1]
    for _ in range(4):
        rig.send_request(forged_request(rig))
    for _ in range(3):
        rig.collect(rig.ecu.on_frame(CanId.DMS_STATUS, forged_status(rig)))
    for _ in range(2):
        rig.collect(rig.ecu.on_frame(CanId.DMS_STATUS, replayed_status))
    request = rig.dms.request(7)
    rig.send_request(request)
    rig.send_request(request)  # the very same frame again
    counts = rig.ecu.counts
    assert (counts["BAD_TAG"], counts["STALE"]) == (4, 1)
    assert (counts["status_bad_tag"], counts["status_stale"]) == (3, 2)
    assert rig.ecu.failure_count == 1  # only the authentic request without a warning


def test_three_refused_authentic_requests_in_a_minute_lock_the_dms_out():
    rig = Rig()
    rig.hold(S.MONITORING, 0.2)
    assert rejected(rig.request(1), ReasonCode.SEQUENCE_NOT_OBSERVED)
    assert rejected(rig.request(2), ReasonCode.SEQUENCE_NOT_OBSERVED)
    third = rig.request(3)
    assert (third.status, third.reason) == (AckStatus.DISTRUSTED, ReasonCode.SEQUENCE_NOT_OBSERVED)
    assert rig.ecu.distrusted

    nonce_acks = len([a for a in rig.acks if a.status is AckStatus.NONCE_ISSUED])
    rig.hold(S.MONITORING, 0.3)
    rig.hold(S.ALERT, ALERT_S)
    rig.hold(S.VERIFICATION, VERIFICATION_S)
    assert len([a for a in rig.acks if a.status is AckStatus.NONCE_ISSUED]) == nonce_acks
    ack = rig.request(0)  # even a perfectly formed request is refused from now on
    assert (ack.status, ack.reason) == (AckStatus.DISTRUSTED, ReasonCode.DISTRUSTED)
    assert not rig.ecu.command.active


def refuse_once(rig: Rig, reason: ReasonCode) -> None:
    if reason is ReasonCode.SEQUENCE_NOT_OBSERVED:
        rig.hold(S.MONITORING, 0.1)
        ack = rig.request(secrets.randbits(32))
    elif reason is ReasonCode.BAD_PERMIT:
        nonce = rig.warn()
        ack = rig.request(nonce, permit=(nonce + 1) & 0xFFFFFFFF)
    elif reason is ReasonCode.NONCE_EXPIRED:
        ack = rig.request(rig.warn(verification_s=NONCE_LIFETIME_S + 0.2))
    else:
        ack = rig.request(rig.warn(), decel=DECEL_CAP_DMS2 + 10)
    assert ack.reason is reason, ack


@pytest.mark.parametrize("reason", [
    ReasonCode.SEQUENCE_NOT_OBSERVED, ReasonCode.BAD_PERMIT, ReasonCode.NONCE_EXPIRED,
    ReasonCode.DECEL_LIMIT,
])
def test_each_refusal_of_an_authentic_request_counts_towards_the_lockout(reason):
    rig = Rig()
    for expected in (1, 2):
        refuse_once(rig, reason)
        assert rig.ecu.failure_count == expected
        assert not rig.ecu.distrusted
    refuse_once(rig, reason)
    assert rig.ecu.distrusted


def test_driver_input_refusals_do_not_count_towards_the_lockout():
    rig = Rig()
    for _ in range(4):
        nonce = rig.warn()
        drive(rig, 0.1, brake_pct=50)
        assert rejected(rig.request(nonce), ReasonCode.DRIVER_INPUT)
    assert rig.ecu.failure_count == 0
    assert not rig.ecu.distrusted


def test_a_refused_request_repeated_at_10_hz_counts_once():
    rig = Rig()
    nonce = rig.warn()
    for _ in range(8):  # the DMS repeats the same request until it hears the answer
        assert rejected(rig.request(nonce, permit=5), ReasonCode.BAD_PERMIT)
        rig.wait(0.1)
    assert rig.ecu.failure_count == 1
    assert not rig.ecu.distrusted


def test_failures_spread_over_more_than_a_minute_do_not_lock_out():
    rig = Rig()
    for i in range(4):
        rig.hold(S.MONITORING, 0.1)
        assert rejected(rig.request(100 + i), ReasonCode.SEQUENCE_NOT_OBSERVED)
        rig.clock.advance(FAILURE_WINDOW_S / 2 + 1)
    assert not rig.ecu.distrusted


def test_distrust_does_not_abort_a_stop_already_under_way():
    rig = Rig()
    rig.accepted_stop()
    for i in range(3):
        rig.request(200 + i)
    assert rig.ecu.distrusted
    assert rig.ecu.command.active
    assert rig.ecu.mrm_status is MrmStatus.DECELERATING


# --- lookalike frames --------------------------------------------------------------------------


def lookalike(can_id: int, data: bytes, kind: str) -> can.Message:
    if kind == "extended":
        return can.Message(arbitration_id=can_id, data=data, is_extended_id=True, is_fd=True)
    if kind == "remote":
        return can.Message(arbitration_id=can_id, is_extended_id=False, is_remote_frame=True,
                           dlc=8)
    return can.Message(arbitration_id=can_id, data=data[:8], is_extended_id=False,
                       is_error_frame=True)


@pytest.mark.parametrize("kind", ["extended", "remote", "error"])
def test_lookalike_of_the_request_is_dropped_unread_and_unanswered(kind):
    rig = Rig()
    nonce = rig.warn()
    genuine = rig.dms.request(nonce)  # everything about it is right except the frame type
    assert rig.ecu.on_message(lookalike(CanId.MRM_REQUEST, genuine, kind)) == []
    assert not rig.ecu.command.active
    assert rig.ecu.counts["frame_type"] == 1
    assert rig.ecu.failure_count == 0
    # it was not even opened: the same bytes in a proper frame are still fresh
    assert rig.send_request(genuine).status is AckStatus.ACCEPTED


@pytest.mark.parametrize("kind", ["extended", "remote", "error"])
def test_lookalike_of_the_status_is_not_a_heartbeat(kind):
    rig = Rig()
    rig.hold(S.MONITORING, 0.3)
    for _ in range(10):  # only lookalikes for a second
        rig.collect(rig.ecu.on_message(lookalike(CanId.DMS_STATUS, rig.dms.status(S.MONITORING),
                                                 kind)))
        rig.wait(0.1)
    assert rig.ecu.dms_lost
    assert rig.ecu.counts["frame_type"] == 10


def test_extended_id_statuses_cannot_stand_in_for_the_warning():
    rig = Rig()
    rig.hold(S.MONITORING, 0.3)
    for state, seconds in ((S.ALERT, ALERT_S), (S.VERIFICATION, VERIFICATION_S)):
        for _ in range(round(seconds / STATUS_PERIOD_S)):
            rig.collect(rig.ecu.on_message(lookalike(CanId.DMS_STATUS, rig.dms.status(state),
                                                     "extended")))
            rig.collect(rig.ecu.on_frame(CanId.DMS_STATUS, rig.dms.status(S.MONITORING)))
            rig.wait(STATUS_PERIOD_S)
    assert not [a for a in rig.acks if a.status is AckStatus.NONCE_ISSUED]
    assert rejected(rig.request(1), ReasonCode.SEQUENCE_NOT_OBSERVED)


def test_plain_frame_off_the_bus_is_processed():
    rig = Rig()
    msg = can.Message(arbitration_id=CanId.DMS_STATUS, data=rig.dms.status(S.MONITORING),
                      is_extended_id=False, is_fd=True)
    rig.collect(rig.ecu.on_message(msg))
    rig.wait(0.2)
    assert not rig.ecu.dms_lost
    rig.wait(0.2)
    assert rig.ecu.dms_lost  # so the heartbeat above had been taken in


def test_ecu_resuming_from_a_persisted_trip_refuses_frames_recorded_before_the_restart():
    rig = Rig()
    rig.accepted_stop()  # the fake DMS runs on trip 1
    restarted = AdasEcu(
        KEY, trip=2, clock=rig.clock,
        status_rx=Receiver(KEY, CanId.DMS_STATUS, last=resume_after(1)),
        request_rx=Receiver(KEY, CanId.MRM_REQUEST, last=resume_after(1)))
    answers = []
    for can_id, frame in rig.wire:
        answers += restarted.on_frame(can_id, frame)
    assert restarted.counts["status_stale"] == len(rig.wire) - 1
    assert restarted.counts["STALE"] == 1
    assert not restarted.command.active
    newer = FakeDms(trip=2)
    restarted.on_frame(CanId.DMS_STATUS, newer.status(S.MONITORING))
    assert restarted.counts["status_stale"] == len(rig.wire) - 1
