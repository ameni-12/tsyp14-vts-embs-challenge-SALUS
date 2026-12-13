"""The DMS wired together, against the fake ECU on the virtual bus, on a hand-wound clock."""

import itertools

import pytest
from dms_rig import POSITION, START, WALL

from salus.dms.app import FAULT_NONE, FAULT_SENSORS, HANDSHAKE_GUARD_S
from salus.dms.state_machine import REQUEST_TIMEOUT_S, Reason
from salus.protocol import keys
from salus.protocol.bus import to_message
from salus.protocol.ids import (
    ALERT_S,
    DECEL_CAP_DMS2,
    STATUS_PERIOD_S,
    VERIFICATION_S,
    AckStatus,
    CanId,
    EventClass,
    Family,
    MrmStatus,
    ReasonCode,
    SystemState,
)
from salus.protocol.interfaces import Evidence, Hint, HmiEvent
from salus.protocol.messages import MrmAck, VehState
from salus.protocol.sealed import open_sealed
from salus.protocol.secure_frame import Sender

S = SystemState
NOMINAL = [S.SUSPECT, S.ALERT, S.VERIFICATION, S.MRM_REQUESTED, S.DECELERATING, S.STOPPED]
CALM = [Evidence(Family.CARDIAC, "ppg", 0.0, 0.05, 0.9),
        Evidence(Family.MOTION, "webcam", 0.0, 0.05, 0.9)]


def psap_key() -> bytes:
    return (keys.state_dir() / keys.PSAP_KEY_NAME).read_bytes()


def after(rig, state: SystemState) -> SystemState:
    """The state the DMS went to from `state`. (With the evidence still there, a cancelled
    episode is followed at once by a new SUSPECT, so the last state is not the one to check.)"""
    return rig.states[rig.states.index(state) + 1]


def first_seen(rig, state: SystemState) -> float:
    return next(t for t, status in rig.ecu.statuses if status.state is state)


# --- the nominal chain -----------------------------------------------------------------------

def test_cardiac_event_runs_the_whole_chain_to_a_stop(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.STOPPED)
    assert rig.states == NOMINAL
    assert rig.ecu.status is AckStatus.ACCEPTED
    assert rig.ecu.mrm is MrmStatus.STOPPED
    assert rig.events[-1] == HmiEvent(S.STOPPED, first_aid=EventClass.C1_CARDIAC)


def test_the_prompt_runs_through_alert_and_verification(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.MRM_REQUESTED)
    assert [e.challenge_id for e in rig.events] == [None, 1, 1, None]


def test_the_ecu_observes_alert_and_verification_for_their_full_durations(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.DECELERATING)
    alert, verification = first_seen(rig, S.ALERT), first_seen(rig, S.VERIFICATION)
    requested = first_seen(rig, S.MRM_REQUESTED)
    assert ALERT_S + HANDSHAKE_GUARD_S <= verification - alert < ALERT_S + 0.3
    assert VERIFICATION_S + HANDSHAKE_GUARD_S <= requested - verification < VERIFICATION_S + 0.3


def test_an_ecu_that_reads_one_period_late_still_observes_the_full_durations(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.SUSPECT)
    rig.ecu_alive = False  # the ECU stalls and reads the first ALERT status a period late
    rig.run_until(S.ALERT)
    rig.ecu_alive = True
    rig.run_until(S.DECELERATING)
    assert rig.app.machine.reject_reason is None
    assert first_seen(rig, S.VERIFICATION) - first_seen(rig, S.ALERT) >= ALERT_S


def test_the_request_respects_the_deceleration_cap_and_is_answered_once(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.STOPPED)
    assert {r.decel_limit_dms2 for r in rig.ecu.requests} == {DECEL_CAP_DMS2}
    assert 1 <= len(rig.ecu.requests) <= 2  # sent until the answer arrives, then no more
    assert rig.ecu.bad_frames == 0


def test_heartbeat_goes_out_every_period_in_every_state(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.STOPPED)
    rig.run(1.0)
    times = [t for t, _ in rig.ecu.statuses]
    assert len(times) == rig.ticks
    assert times[0] == START
    assert all(b - a == pytest.approx(STATUS_PERIOD_S) for a, b in itertools.pairwise(times))
    assert {status.state for _, status in rig.ecu.statuses} == {S.MONITORING, *NOMINAL}


def test_status_carries_the_state_and_nothing_that_hints_at_the_medical_cause(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.VERIFICATION)
    rig.ecu.step()
    _, status = rig.ecu.statuses[-1]
    assert status.state is S.VERIFICATION
    assert rig.app.decision.confidence_pct >= 80  # known inside the DMS, not put on the bus
    assert (status.confidence_pct, status.healthy) == (0, frozenset())
    assert status.fault == FAULT_NONE


# --- the sealed report -----------------------------------------------------------------------

def test_sealed_report_is_sent_three_times_and_opens_with_the_psap_key(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.STOPPED)
    rig.run(1.0)
    assert len(rig.ecu.emergency) == 3
    assert len(set(rig.ecu.emergency)) == 1
    info = open_sealed(psap_key(), rig.ecu.emergency[0])
    assert info.event_class is EventClass.C1_CARDIAC
    assert info.families == {Family.CARDIAC, Family.MOTION, Family.VEHICLE}
    assert 80 <= info.confidence_pct <= 100
    assert info.unix_time == WALL
    assert (info.lat_deg, info.lon_deg) == pytest.approx(POSITION)
    assert info.speed_kmh == 0
    assert info.occupants == 1


def test_one_stop_gives_one_report_even_when_acks_arrive_together(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.DECELERATING)
    rig.clock.t += 1.0
    for _ in range(3):  # the ECU got ahead: three STOPPED acks wait in the same poll
        rig.ecu.step()
    rig.run(1.0)
    assert len(rig.ecu.emergency) == 3
    assert len(set(rig.ecu.emergency)) == 1


def test_no_report_before_the_vehicle_has_stopped(make_rig):
    rig = make_rig("cardiac", stop_after_s=5.0)
    rig.run_until(S.DECELERATING)
    rig.run(2.0)
    assert rig.ecu.emergency == []


def test_seizure_is_reported_as_c2(make_rig):
    rig = make_rig("seizure")
    rig.run_until(S.STOPPED)
    rig.run(0.5)
    assert rig.events[-1].first_aid is EventClass.C2_SEIZURE
    assert open_sealed(psap_key(), rig.ecu.emergency[0]).event_class is EventClass.C2_SEIZURE


# --- things that must not lead to a stop -----------------------------------------------------

def test_normal_driving_never_leaves_monitoring(make_rig):
    rig = make_rig("normal")
    rig.run(40.0)
    assert rig.events == []
    assert {status.state for _, status in rig.ecu.statuses} == {S.MONITORING}
    assert rig.ecu.requests == []


def test_a_single_firing_family_never_triggers(make_rig):
    rig = make_rig()
    rig.extra = [Evidence(Family.CARDIAC, "ppg", 0.0, 1.0, 1.0, Hint.PULSE_LOSS),
                 Evidence(Family.MOTION, "webcam", 0.0, 0.05, 0.9),
                 Evidence(Family.VEHICLE, "scripted", 0.0, 0.0, 1.0)]
    rig.run(60.0)
    assert rig.app.decision.firing == {Family.CARDIAC}
    assert rig.events == []
    assert rig.ecu.requests == []


def test_false_alarm_is_cancelled_by_the_drivers_answer(make_rig):
    rig = make_rig("false_alarm_recovered")
    rig.run(30.0)
    assert rig.states == [S.SUSPECT, S.ALERT, S.MONITORING]
    assert rig.app.machine.reason is Reason.DRIVER_RESPONSE
    assert rig.ecu.requests == []
    assert rig.ecu.status is AckStatus.IDLE


@pytest.mark.parametrize("state", [S.ALERT, S.VERIFICATION])
def test_driver_input_on_the_vehicle_bus_cancels_before_the_request(make_rig, state):
    rig = make_rig("cardiac")
    rig.run_until(state)
    rig.ecu.vehicle = VehState(90.0, 12.0, 20, 0, 0)  # the driver turns the wheel
    rig.run(0.2)
    assert after(rig, state) is S.MONITORING
    assert S.MRM_REQUESTED not in rig.states
    assert rig.ecu.requests == []


def test_phone_answer_cancels_during_verification(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.VERIFICATION)
    rig.app.store.put(Evidence(Family.RESPONSIVENESS, "phone-button", rig.clock.t, 0.0, 1.0,
                               Hint.RESPONDED))
    rig.run(0.2)
    assert after(rig, S.VERIFICATION) is S.MONITORING
    assert rig.ecu.requests == []


# --- degraded mode ---------------------------------------------------------------------------

def test_starts_degraded_until_two_families_report(make_rig):
    rig = make_rig()
    rig.run(0.3)
    assert rig.events == [HmiEvent(S.DEGRADED, lost_sensor="cardiac")]
    assert rig.ecu.statuses[-1][1].fault == FAULT_SENSORS
    rig.extra = CALM
    rig.run(0.6)
    assert rig.states == [S.DEGRADED, S.MONITORING]


def test_sensor_loss_degrades_warns_and_never_triggers(make_rig):
    rig = make_rig("sensor_loss")
    rig.run(11.0)
    assert rig.events == [HmiEvent(S.DEGRADED, lost_sensor="scenario-ppg")]
    _, status = rig.ecu.statuses[-1]
    assert (status.state, status.fault) == (S.DEGRADED, FAULT_SENSORS)
    assert rig.app.decision.healthy == {Family.VEHICLE}
    rig.run(4.0)
    assert rig.states == [S.DEGRADED, S.MONITORING]
    assert rig.ecu.requests == []


def test_silent_vehicle_bus_takes_the_vehicle_family_out_of_the_healthy_set(make_rig):
    rig = make_rig()
    rig.extra = CALM
    rig.run(1.0)
    assert Family.VEHICLE in rig.app.decision.healthy
    rig.ecu.send_vehicle_state = False
    rig.run(1.0)
    assert rig.app.decision.healthy == {Family.CARDIAC, Family.MOTION}
    assert rig.state is S.MONITORING


# --- rejection, silence, cancel --------------------------------------------------------------

def test_rejection_returns_to_monitoring_and_keeps_the_reason(make_rig):
    rig = make_rig("cardiac")
    rig.ecu.force_reject = ReasonCode.BAD_PERMIT
    rig.run_until(S.MRM_REQUESTED)
    rig.tick()
    assert after(rig, S.MRM_REQUESTED) is S.MONITORING
    assert rig.app.machine.reject_reason is ReasonCode.BAD_PERMIT
    rig.run(1.0)
    assert rig.app.machine.reject_reason is ReasonCode.BAD_PERMIT
    assert rig.ecu.emergency == []
    assert rig.ecu.mrm is MrmStatus.NONE


def test_driver_input_seen_only_by_the_ecu_is_a_rejection(make_rig):
    rig = make_rig("cardiac")
    rig.ecu.driver_input = True
    rig.run_until(S.MRM_REQUESTED)
    rig.run(0.3)
    assert rig.app.machine.reject_reason is ReasonCode.DRIVER_INPUT


def test_repeated_rejections_end_in_distrust(make_rig):
    rig = make_rig("cardiac")
    rig.ecu.force_reject = ReasonCode.BAD_PERMIT
    rig.run(30.0)
    assert rig.ecu.status is AckStatus.DISTRUSTED
    assert rig.app.machine.reject_reason is ReasonCode.DISTRUSTED
    assert S.DECELERATING not in rig.states


def test_without_an_ecu_no_request_is_sent_and_the_dms_gives_up(make_rig):
    rig = make_rig("cardiac", ecu_alive=False)
    rig.run_until(S.MRM_REQUESTED)
    rig.run(REQUEST_TIMEOUT_S)
    assert rig.state is S.MONITORING
    assert rig.app.machine.reason is Reason.NO_ANSWER
    rig.ecu.send_vehicle_state = False
    rig.ecu.step()  # only now does the ECU read what the DMS put on the bus
    assert rig.ecu.requests == []
    assert len(rig.ecu.statuses) == rig.ticks


def test_cancel_at_the_ecu_means_override_and_no_report(make_rig):
    rig = make_rig("cardiac", stop_after_s=5.0)
    rig.run_until(S.DECELERATING)
    rig.ecu.cancel()
    rig.run(1.0)
    assert rig.events[-1] == HmiEvent(S.OVERRIDE)
    assert rig.ecu.emergency == []


def test_a_forged_accept_does_not_move_the_dms(make_rig):
    rig = make_rig("cardiac", ecu_alive=False)
    rig.run_until(S.MRM_REQUESTED)
    forged = Sender(bytes(16), CanId.MRM_ACK, trip=1).seal(
        MrmAck(AckStatus.ACCEPTED, ReasonCode.OK, MrmStatus.DECELERATING, 0).pack())
    rig.ecu.bus.send(to_message(CanId.MRM_ACK, forged))
    rig.run(0.2)
    assert rig.state is S.MRM_REQUESTED
    assert rig.app.client.rejected["tag"] == 1


def test_a_flood_of_sources_cannot_crowd_out_the_vehicle_evidence(make_rig):
    rig = make_rig()
    with pytest.raises(ValueError):
        for i in range(1000):
            rig.app.store.put(Evidence(Family.MOTION, f"flood-{i}", rig.clock.t, 0.0, 1.0))
    rig.run(1.0)
    assert Family.VEHICLE in rig.app.decision.healthy


def test_live_readings_are_copied_into_the_sealed_report(make_rig):
    from salus.sensors.readings import Readings

    readings = Readings(lambda: 0.0)
    readings.update("pulse", "simulated", hr_bpm=None, quality="no pulse", irregular_pct=None)
    readings.update("ecg", "simulated", hr_bpm=None, beats_30s=12, ventricular_pct=33.4,
                    counts={})
    rig = make_rig("cardiac", readings=readings)
    rig.run_until(S.STOPPED)
    info = open_sealed(psap_key(), rig.ecu.emergency[0])
    assert (info.pulse_bpm, info.pulse_irregular_pct, info.ecg_bpm, info.ecg_ventricular_pct,
            info.vitals_simulated) == (0, 255, 0, 33, True)


def test_ecg_rhythm_and_seat_belt_breathing_are_copied_into_the_sealed_report(make_rig):
    from salus.protocol.sealed import EcgRhythm
    from salus.sensors.readings import Readings

    readings = Readings(lambda: 0.0)
    readings.update("ecg", "simulated", hr_bpm=None, beats_30s=0, ventricular_pct=None,
                    counts={}, rhythm="NO_BEATS")
    readings.update("breathing", "simulated", rate_bpm=4.4)
    rig = make_rig("cardiac", readings=readings)
    rig.run_until(S.STOPPED)
    info = open_sealed(psap_key(), rig.ecu.emergency[0])
    assert (info.ecg_rhythm, info.breaths_per_min) == (EcgRhythm.NO_BEATS, 4)


def test_stopped_breathing_is_reported_as_zero_and_a_missing_belt_as_not_measured(make_rig):
    from salus.protocol.sealed import NOT_MEASURED
    from salus.sensors.readings import Readings

    readings = Readings(lambda: 0.0)
    readings.update("breathing", "simulated", rate_bpm=0.0)
    rig = make_rig("cardiac", readings=readings)
    rig.run_until(S.STOPPED)
    assert open_sealed(psap_key(), rig.ecu.emergency[0]).breaths_per_min == 0
    rig = make_rig("cardiac", readings=Readings(lambda: 0.0))
    rig.run_until(S.STOPPED)
    assert open_sealed(psap_key(), rig.ecu.emergency[0]).breaths_per_min == NOT_MEASURED


def test_without_readings_the_report_says_not_measured(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.STOPPED)
    info = open_sealed(psap_key(), rig.ecu.emergency[0])
    assert (info.pulse_bpm, info.pulse_irregular_pct, info.vitals_simulated) == (0, 255, False)
