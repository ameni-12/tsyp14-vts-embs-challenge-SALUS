"""The ADAS ECU decision logic, driven by a fake DMS and a clock the test moves."""


import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from vehicle_ecu_rig import Rig, drive, rejected
from vehicle_fakes import KEY, OTHER_KEY, FakeDms

from cabinguard.protocol.ids import (
    ALERT_S,
    DECEL_CAP_DMS2,
    NONCE_LIFETIME_S,
    VERIFICATION_S,
    AckStatus,
    CanId,
    MrmStatus,
    ReasonCode,
    RequestType,
    SystemState,
)
from cabinguard.vehicle.ecu import AdasEcu

S = SystemState


# --- the accepted path -------------------------------------------------------------------------


def test_stop_is_accepted_after_the_full_warning_with_a_valid_permit():
    rig = Rig()
    ack = rig.request(rig.warn())
    assert (ack.status, ack.reason, ack.mrm_status) == (
        AckStatus.ACCEPTED, ReasonCode.OK, MrmStatus.DECELERATING)
    assert rig.ecu.command.active
    assert rig.ecu.command.decel_ms2 == pytest.approx(2.5)


def test_ecu_does_not_brake_before_any_request():
    rig = Rig()
    rig.warn()
    assert not rig.ecu.command.active
    assert rig.ecu.command.decel_ms2 == 0.0
    assert rig.ecu.mrm_status is MrmStatus.NONE


def test_nonce_is_issued_when_verification_is_first_seen_and_repeated_at_10_hz():
    rig = Rig()
    rig.hold(S.MONITORING, 0.3)
    rig.hold(S.ALERT, ALERT_S)
    assert not rig.acks
    rig.hold(S.VERIFICATION, 1.0)
    issued = [a for a in rig.acks if a.status is AckStatus.NONCE_ISSUED]
    assert 10 <= len(issued) <= 12
    assert len({a.nonce for a in issued}) == 1
    assert 0 < issued[0].nonce <= 0xFFFFFFFF


def test_each_event_gets_a_fresh_nonce():
    nonces = set()
    for _ in range(8):
        rig = Rig()
        nonces.add(rig.warn())
    assert len(nonces) == 8


def test_repeats_of_an_accepted_request_are_harmless():
    rig = Rig()
    nonce = rig.accepted_stop()
    for _ in range(5):  # the DMS repeats at 10 Hz until it hears the answer
        rig.wait(0.1)
        ack = rig.request(nonce)
        assert (ack.status, ack.reason) == (AckStatus.ACCEPTED, ReasonCode.OK)
    assert not rig.ecu.distrusted
    assert rig.ecu.failure_count == 0
    assert rig.ecu.mrm_status is MrmStatus.DECELERATING


def test_stop_reaches_standstill_and_reports_stopped():
    rig = Rig()
    rig.accepted_stop()
    rig.collect(rig.ecu.on_vehicle(speed_kmh=0.0, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=False))
    assert rig.ecu.mrm_status is MrmStatus.STOPPED
    assert rig.acks[-1].mrm_status is MrmStatus.STOPPED
    assert rig.ecu.command.active  # the car is held at standstill


def test_progress_is_reported_at_10_hz_during_the_stop():
    rig = Rig()
    rig.accepted_stop()
    before = len(rig.acks)
    rig.hold(S.DECELERATING, 1.0)
    progress = rig.acks[before:]
    assert 9 <= len(progress) <= 11
    assert all(a.status is AckStatus.ACCEPTED and a.mrm_status is MrmStatus.DECELERATING
               for a in progress)


# --- one test per refusal reason ---------------------------------------------------------------


def test_request_with_a_forged_tag_is_refused_bad_tag():
    rig = Rig()
    nonce = rig.warn()
    frame = bytearray(rig.dms.request(nonce))
    frame[-1] ^= 0x01
    assert rejected(rig.send_request(bytes(frame)), ReasonCode.BAD_TAG)
    assert not rig.ecu.command.active


def test_request_sealed_under_another_key_is_refused_bad_tag():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.send_request(FakeDms(OTHER_KEY).request(nonce)), ReasonCode.BAD_TAG)
    assert not rig.ecu.command.active


def test_request_of_the_wrong_length_is_refused_bad_tag():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.send_request(rig.dms.request(nonce)[:12]), ReasonCode.BAD_TAG)


def test_replayed_request_is_refused_stale_and_does_not_restart_the_stop():
    rig = Rig()
    rig.accepted_stop()
    recorded = rig.wire[-1][1]
    rig.collect(rig.ecu.on_vehicle(speed_kmh=40.0, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=True))
    assert not rig.ecu.command.active
    ack = rig.send_request(recorded)
    assert rejected(ack, ReasonCode.STALE)
    assert not rig.ecu.command.active
    assert rig.ecu.failure_count == 0  # a replay is refused but is not proof of a broken DMS


def test_whole_recorded_event_replayed_does_not_brake():
    rig = Rig()
    rig.accepted_stop()
    recorded = list(rig.wire)
    rig.collect(rig.ecu.on_vehicle(speed_kmh=40.0, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=True))
    rig.wait(5.0)
    for can_id, frame in recorded:
        rig.collect(rig.ecu.on_frame(can_id, frame))
        rig.wait(0.1)
    assert not rig.ecu.command.active


def test_recorded_event_replayed_to_a_restarted_ecu_does_not_brake():
    """A restarted ECU has forgotten the counters, so the statuses pass; the old permit does not."""
    rig = Rig()
    rig.accepted_stop()
    restarted = AdasEcu(KEY, trip=2, clock=rig.clock)
    for can_id, frame in rig.wire:
        restarted.on_frame(can_id, frame)
        rig.clock.advance(0.1)
        restarted.tick()
    assert not restarted.command.active


def test_wrong_permit_is_refused_bad_permit():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.request(nonce, permit=0x12345678), ReasonCode.BAD_PERMIT)
    assert not rig.ecu.command.active


def test_permit_for_another_nonce_is_refused_bad_permit():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.request(nonce ^ 1), ReasonCode.BAD_PERMIT)


def test_authentic_request_that_is_not_a_stop_is_refused_bad_permit():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.request(nonce, request_type=RequestType.NONE), ReasonCode.BAD_PERMIT)
    assert not rig.ecu.command.active


def test_request_after_the_nonce_lifetime_is_refused_nonce_expired():
    rig = Rig()
    nonce = rig.warn(verification_s=NONCE_LIFETIME_S + 0.2)
    assert rejected(rig.request(nonce), ReasonCode.NONCE_EXPIRED)
    assert not rig.ecu.command.active


def test_nonce_is_single_use_even_when_the_first_request_was_refused():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.request(nonce, decel=DECEL_CAP_DMS2 + 5), ReasonCode.DECEL_LIMIT)
    assert rejected(rig.request(nonce), ReasonCode.NONCE_EXPIRED)
    assert not rig.ecu.command.active


def test_bad_permit_burns_the_nonce():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.request(nonce, permit=1), ReasonCode.BAD_PERMIT)
    assert rejected(rig.request(nonce), ReasonCode.NONCE_EXPIRED)


def test_nonce_lifetime_is_checked_on_the_request_itself():
    rig = Rig()
    nonce = rig.warn()
    rig.clock.advance(NONCE_LIFETIME_S - VERIFICATION_S + 0.1)  # no timer has run in between
    assert rejected(rig.request(nonce), ReasonCode.NONCE_EXPIRED)
    assert not rig.ecu.command.active


def test_nonce_is_revoked_when_the_driver_answers_and_the_dms_returns_to_monitoring():
    rig = Rig()
    nonce = rig.warn(verification_s=1.0)
    before = len(rig.acks)
    rig.hold(S.MONITORING, 0.5)
    assert rig.acks[before:] == []  # the nonce is no longer advertised
    assert rejected(rig.request(nonce), ReasonCode.SEQUENCE_NOT_OBSERVED)
    assert not rig.ecu.command.active


def test_dms_that_skips_the_driver_warning_is_refused():
    rig = Rig()
    rig.hold(S.MONITORING, 0.3)
    rig.hold(S.VERIFICATION, VERIFICATION_S)  # no ALERT: the driver was never warned
    assert rejected(rig.request(rig.nonce()), ReasonCode.SEQUENCE_NOT_OBSERVED)
    assert not rig.ecu.command.active


def test_request_with_no_warning_at_all_is_refused():
    rig = Rig()
    rig.hold(S.MONITORING, 1.0)
    assert rejected(rig.request(0xDEADBEEF), ReasonCode.SEQUENCE_NOT_OBSERVED)


@pytest.mark.parametrize(("alert_s", "verification_s"), [
    (0.5, VERIFICATION_S),  # alert cut short
    (ALERT_S, 1.0),  # verification cut short
    (ALERT_S - 0.3, VERIFICATION_S),  # just outside the tolerance
    (ALERT_S, VERIFICATION_S - 0.3),
])
def test_shortened_warning_is_refused(alert_s, verification_s):
    rig = Rig()
    nonce = rig.warn(alert_s=alert_s, verification_s=verification_s)
    assert rejected(rig.request(nonce), ReasonCode.SEQUENCE_NOT_OBSERVED)
    assert not rig.ecu.command.active


def test_warning_one_status_period_short_is_within_tolerance():
    rig = Rig()
    nonce = rig.warn(alert_s=ALERT_S - 0.1, verification_s=VERIFICATION_S - 0.1)
    assert rig.request(nonce).status is AckStatus.ACCEPTED


def test_warning_in_the_wrong_order_is_refused():
    rig = Rig()
    rig.hold(S.VERIFICATION, VERIFICATION_S)
    rig.hold(S.ALERT, ALERT_S)
    assert rejected(rig.request(rig.nonce()), ReasonCode.SEQUENCE_NOT_OBSERVED)


def test_verification_padded_with_mrm_requested_statuses_is_refused():
    rig = Rig()
    nonce = rig.warn(verification_s=0.5)
    rig.hold(S.MRM_REQUESTED, 2.0)  # claims the request state early; the challenge lasted 0.5 s
    assert rejected(rig.request(nonce), ReasonCode.SEQUENCE_NOT_OBSERVED)


def test_request_arriving_after_the_mrm_requested_status_is_accepted():
    rig = Rig()
    nonce = rig.warn()
    rig.hold(S.MRM_REQUESTED, 0.2)
    assert rig.request(nonce).status is AckStatus.ACCEPTED


def test_request_above_the_deceleration_cap_is_refused_decel_limit():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.request(nonce, decel=DECEL_CAP_DMS2 + 1), ReasonCode.DECEL_LIMIT)
    assert not rig.ecu.command.active


def test_request_with_a_zero_deceleration_limit_is_refused_decel_limit():
    rig = Rig()
    nonce = rig.warn()
    assert rejected(rig.request(nonce, decel=0), ReasonCode.DECEL_LIMIT)


@pytest.mark.parametrize("inputs", [
    {"brake_pct": 30},
    {"steering_deg": 25.0},
    {"accel_pct": 60},
    {"cancel": True},
])
def test_stop_is_refused_while_the_driver_is_acting(inputs):
    rig = Rig()
    drive(rig, 0.2)
    nonce = rig.warn()
    drive(rig, 0.2)
    drive(rig, 0.1, **inputs)
    assert rejected(rig.request(nonce), ReasonCode.DRIVER_INPUT)
    assert not rig.ecu.command.active


def test_steady_pedal_and_wheel_are_not_driver_input():
    rig = Rig()
    drive(rig, 0.2, accel_pct=35, steering_deg=-3.0)
    nonce = rig.warn()
    drive(rig, 0.2, accel_pct=35, steering_deg=-3.0)  # a slumped driver's foot still rests there
    assert rig.request(nonce).status is AckStatus.ACCEPTED


def test_refusal_is_repeated_unchanged_when_the_same_request_is_repeated():
    rig = Rig()
    nonce = rig.warn()
    drive(rig, 0.1, brake_pct=40)
    assert rejected(rig.request(nonce), ReasonCode.DRIVER_INPUT)
    assert rejected(rig.request(nonce), ReasonCode.DRIVER_INPUT)
    assert rig.ecu.failure_count == 0


# --- loss of the DMS ---------------------------------------------------------------------------


def test_dms_silence_is_flagged_and_never_brakes():
    rig = Rig()
    rig.hold(S.MONITORING, 0.5)
    assert not rig.ecu.dms_lost
    rig.wait(0.35)
    assert rig.ecu.dms_lost
    assert rig.acks[-1].reason is ReasonCode.DMS_LOST
    rig.wait(30.0)
    assert not rig.ecu.command.active
    assert rig.ecu.mrm_status is MrmStatus.NONE


def test_dms_silence_in_the_middle_of_the_warning_does_not_brake():
    rig = Rig()
    rig.hold(S.MONITORING, 0.3)
    rig.hold(S.ALERT, ALERT_S)
    rig.hold(S.VERIFICATION, 1.0)
    rig.wait(10.0)
    assert rig.ecu.dms_lost
    assert not rig.ecu.command.active


def test_request_arriving_while_the_heartbeat_is_lost_is_refused():
    rig = Rig()
    rig.hold(S.MONITORING, 0.3)
    rig.hold(S.ALERT, ALERT_S)
    rig.hold(S.VERIFICATION, VERIFICATION_S - 0.2)
    nonce = rig.nonce()
    rig.wait(0.4)
    assert rig.ecu.dms_lost
    assert rejected(rig.request(nonce), ReasonCode.SEQUENCE_NOT_OBSERVED)
    assert not rig.ecu.command.active


def test_warning_interrupted_by_silence_must_be_observed_again():
    rig = Rig()
    rig.hold(S.MONITORING, 0.3)
    rig.hold(S.ALERT, ALERT_S)
    rig.hold(S.VERIFICATION, 1.0)
    rig.wait(0.5)  # heartbeat gap: the ECU did not see what the DMS did
    rig.hold(S.VERIFICATION, 1.5)
    assert not rig.ecu.dms_lost
    assert rejected(rig.request(rig.nonce()), ReasonCode.SEQUENCE_NOT_OBSERVED)


def test_stop_already_accepted_continues_to_standstill_when_the_dms_is_lost():
    rig = Rig()
    rig.accepted_stop()
    rig.wait(2.0)
    assert rig.ecu.dms_lost
    assert rig.ecu.command.active
    assert rig.acks[-1].status is AckStatus.ACCEPTED
    assert rig.acks[-1].reason is ReasonCode.DMS_LOST
    rig.collect(rig.ecu.on_vehicle(speed_kmh=0.0, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=False))
    assert rig.ecu.mrm_status is MrmStatus.STOPPED


def test_dms_lost_flag_clears_when_the_heartbeat_returns():
    rig = Rig()
    rig.hold(S.MONITORING, 0.2)
    rig.wait(1.0)
    assert rig.ecu.dms_lost
    rig.hold(S.MONITORING, 0.1)
    assert not rig.ecu.dms_lost


# --- cancel ------------------------------------------------------------------------------------


def test_cancel_ends_the_manoeuvre_with_status_cancelled():
    rig = Rig()
    nonce = rig.accepted_stop()
    rig.collect(rig.ecu.on_vehicle(speed_kmh=50.0, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=True))
    assert rig.ecu.mrm_status is MrmStatus.CANCELLED
    assert rig.acks[-1].mrm_status is MrmStatus.CANCELLED
    assert not rig.ecu.command.active
    assert rig.ecu.command.decel_ms2 == 0.0
    # the DMS repeating its old request must not restart the stop
    assert rig.request(nonce).status is AckStatus.REJECTED
    assert not rig.ecu.command.active


def test_cancel_releases_a_car_held_at_standstill():
    rig = Rig()
    rig.accepted_stop()
    still = {"speed_kmh": 0.0, "accel_pct": 0, "brake_pct": 0, "steering_deg": 0.0}
    rig.collect(rig.ecu.on_vehicle(**still, cancel=False))
    rig.collect(rig.ecu.on_vehicle(**still, cancel=True))
    assert rig.ecu.mrm_status is MrmStatus.CANCELLED
    assert not rig.ecu.command.active


def test_cancelled_is_reported_for_a_while_then_the_ecu_returns_to_idle():
    rig = Rig()
    rig.accepted_stop()
    rig.collect(rig.ecu.on_vehicle(speed_kmh=50.0, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=True))
    before = len(rig.acks)
    rig.hold(S.OVERRIDE, 0.5)
    assert all(a.mrm_status is MrmStatus.CANCELLED for a in rig.acks[before:])
    assert len(rig.acks) > before
    rig.hold(S.MONITORING, 3.0)
    assert rig.ecu.mrm_status is MrmStatus.NONE
    quiet = len(rig.acks)
    rig.hold(S.MONITORING, 1.0)
    assert len(rig.acks) == quiet


# --- robustness --------------------------------------------------------------------------------


def test_frames_on_other_ids_are_ignored():
    rig = Rig()
    assert rig.ecu.on_frame(CanId.VEH_STATE, bytes(20)) == []
    assert rig.ecu.on_frame(0x7FF, b"\x00") == []
    assert rig.ecu.failure_count == 0


@settings(max_examples=60, deadline=None)
@given(decel=st.integers(0, 255), inhibit=st.booleans(), speed=st.floats(0.0, 250.0))
def test_commanded_deceleration_never_exceeds_the_cap(decel, inhibit, speed):
    rig = Rig()
    nonce = rig.warn()
    ack = rig.request(nonce, decel=decel, inhibit=inhibit)
    rig.collect(rig.ecu.on_vehicle(speed_kmh=speed, accel_pct=0, brake_pct=0, steering_deg=0.0,
                                   cancel=False))
    assert rig.ecu.command.decel_ms2 <= DECEL_CAP_DMS2 / 10
    assert (ack.status is AckStatus.ACCEPTED) == (1 <= decel <= DECEL_CAP_DMS2)
    assert rig.ecu.command.active == (ack.status is AckStatus.ACCEPTED)


def test_ecu_applies_its_own_cap_even_if_a_larger_limit_got_through():
    rig = Rig()
    rig.accepted_stop()
    rig.ecu._decel_dms2 = 90  # stand-in for a checking bug upstream of the brake command
    assert rig.ecu.command.decel_ms2 == pytest.approx(DECEL_CAP_DMS2 / 10)
