"""The response state machine: every transition, its timing boundary, and what it tells the HMI."""

import pytest

from cabinguard.dms.state_machine import (
    EVIDENCE_GAP_S,
    OVERRIDE_HOLD_S,
    REQUEST_TIMEOUT_S,
    Reason,
    StateMachine,
)
from cabinguard.protocol.ids import (
    ALERT_S,
    MIN_FAMILIES,
    SUSPECT_TICKS,
    TICK_S,
    VERIFICATION_S,
    AckStatus,
    EventClass,
    MrmStatus,
    ReasonCode,
    SystemState,
)
from cabinguard.protocol.interfaces import HmiEvent
from cabinguard.protocol.messages import MrmAck

SUSPECT_S = SUSPECT_TICKS * TICK_S
EPS = 1e-6
S = SystemState


class Clock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def ack(status=AckStatus.IDLE, reason=ReasonCode.OK, mrm=MrmStatus.NONE, nonce=0) -> MrmAck:
    return MrmAck(status, reason, mrm, nonce)


class Rig:
    """A machine plus shorthand for the inputs that stay the same from call to call."""

    def __init__(self, **kwargs) -> None:
        self.clock = Clock()
        self.sm = StateMachine(self.clock, **kwargs)

    def update(self, triggered=True, healthy=3, **kwargs) -> list[HmiEvent]:
        return self.sm.update(triggered=triggered, healthy=healthy, **kwargs)

    def advance(self, dt: float, **kwargs) -> list[HmiEvent]:
        self.clock.t += dt
        return self.update(**kwargs)

    def drive_to(self, target: SystemState, **kwargs) -> None:
        """Walk the nominal path with evidence present until `target` is reached."""
        self.update(**kwargs)
        for dwell in (SUSPECT_S, ALERT_S, VERIFICATION_S):
            if self.sm.state is target:
                return
            self.advance(dwell, **kwargs)
        if target is S.MRM_REQUESTED:
            assert self.sm.state is target
            return
        self.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.DECELERATING))
        if target is S.STOPPED:
            self.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.STOPPED))
        assert self.sm.state is target


@pytest.fixture
def rig() -> Rig:
    return Rig()


def test_starts_monitoring_and_stays_there_without_evidence(rig):
    assert rig.sm.state is S.MONITORING
    assert rig.update(triggered=False) == []
    assert rig.sm.state is S.MONITORING


def test_trigger_moves_monitoring_to_suspect(rig):
    assert rig.update() == [HmiEvent(S.SUSPECT)]
    assert rig.sm.reason is Reason.LAYER_A


def test_suspect_holds_until_two_ticks_have_passed(rig):
    rig.update()
    assert rig.advance(SUSPECT_S - EPS) == []
    assert rig.sm.state is S.SUSPECT


def test_suspect_becomes_alert_with_a_challenge_after_two_ticks(rig):
    rig.update()
    assert rig.advance(SUSPECT_S) == [HmiEvent(S.ALERT, challenge_id=1)]


def test_suspect_returns_to_monitoring_when_evidence_clears(rig):
    rig.update()
    assert rig.advance(TICK_S, triggered=False) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.EVIDENCE_CLEARED


def test_alert_holds_until_its_full_duration(rig):
    rig.drive_to(S.ALERT)
    assert rig.advance(ALERT_S - EPS) == []
    assert rig.sm.state is S.ALERT


def test_alert_becomes_verification_keeping_the_challenge(rig):
    rig.drive_to(S.ALERT)
    assert rig.advance(ALERT_S) == [HmiEvent(S.VERIFICATION, challenge_id=1)]


def test_verification_holds_until_its_full_duration(rig):
    rig.drive_to(S.VERIFICATION)
    assert rig.advance(VERIFICATION_S - EPS) == []
    assert rig.sm.state is S.VERIFICATION


def test_verification_becomes_mrm_requested(rig):
    rig.drive_to(S.VERIFICATION)
    assert rig.advance(VERIFICATION_S) == [HmiEvent(S.MRM_REQUESTED)]


def test_guard_lengthens_alert_and_verification_only():
    rig = Rig(guard_s=0.25)  # eighths of a second are exact in binary, so the boundary is too
    rig.update()
    rig.advance(SUSPECT_S)
    assert rig.sm.state is S.ALERT
    rig.advance(ALERT_S + 0.125)
    assert rig.sm.state is S.ALERT
    rig.advance(0.125)
    assert rig.sm.state is S.VERIFICATION
    rig.advance(VERIFICATION_S + 0.125)
    assert rig.sm.state is S.VERIFICATION
    rig.advance(0.125)
    assert rig.sm.state is S.MRM_REQUESTED


def test_each_new_alert_gets_a_new_challenge_id(rig):
    rig.drive_to(S.ALERT)
    rig.advance(0.1, response_t=rig.clock.t + 0.1)
    assert rig.sm.state is S.MONITORING
    rig.update()
    assert rig.advance(SUSPECT_S) == [HmiEvent(S.ALERT, challenge_id=2)]


@pytest.mark.parametrize("state", [S.SUSPECT, S.ALERT, S.VERIFICATION, S.MRM_REQUESTED])
def test_driver_response_before_acceptance_returns_to_monitoring(rig, state):
    rig.drive_to(state)
    assert rig.advance(0.1, response_t=rig.clock.t + 0.1) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.DRIVER_RESPONSE


def test_response_from_before_the_episode_does_not_cancel_it(rig):
    old = rig.clock.t - 0.5
    rig.update(response_t=old)
    rig.advance(SUSPECT_S, response_t=old)
    assert rig.sm.state is S.ALERT


def test_driver_response_after_acceptance_does_not_stop_the_manoeuvre(rig):
    rig.drive_to(S.DECELERATING)
    assert rig.advance(0.1, response_t=rig.clock.t + 0.1) == []
    assert rig.sm.state is S.DECELERATING


@pytest.mark.parametrize("state", [S.ALERT, S.VERIFICATION])
def test_short_evidence_gap_is_tolerated(rig, state):
    rig.drive_to(state)
    rig.advance(0.1, triggered=False)
    assert rig.advance(EVIDENCE_GAP_S - EPS, triggered=False) == []
    assert rig.sm.state is state


@pytest.mark.parametrize("state", [S.ALERT, S.VERIFICATION])
def test_long_evidence_gap_returns_to_monitoring(rig, state):
    rig.drive_to(state)
    rig.advance(0.1, triggered=False)
    assert rig.advance(EVIDENCE_GAP_S, triggered=False) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.EVIDENCE_CLEARED


def test_evidence_gap_restarts_when_evidence_returns(rig):
    rig.drive_to(S.VERIFICATION)
    rig.advance(0.1, triggered=False)
    rig.advance(0.6)
    rig.advance(0.1, triggered=False)
    rig.advance(0.6, triggered=False)
    assert rig.sm.state is S.VERIFICATION


@pytest.mark.parametrize("state", [S.MONITORING, S.SUSPECT, S.ALERT, S.VERIFICATION])
def test_too_few_healthy_families_means_degraded(rig, state):
    if state is not S.MONITORING:
        rig.drive_to(state)
    events = rig.advance(0.1, healthy=MIN_FAMILIES - 1, lost_sensor="webcam")
    assert events == [HmiEvent(S.DEGRADED, lost_sensor="webcam")]
    assert rig.sm.reason is Reason.SENSORS_LOST


def test_degraded_cannot_trigger(rig):
    rig.update(healthy=1)
    for _ in range(40):
        assert rig.advance(TICK_S, triggered=True, healthy=1) == []
    assert rig.sm.state is S.DEGRADED


def test_degraded_recovers_to_monitoring_when_families_return(rig):
    rig.update(healthy=0)
    assert rig.advance(0.1, triggered=False, healthy=MIN_FAMILIES) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.SENSORS_RESTORED


@pytest.mark.parametrize("state", [S.MRM_REQUESTED, S.DECELERATING, S.STOPPED])
def test_sensor_loss_after_the_request_does_not_abandon_it(rig, state):
    rig.drive_to(state)
    assert rig.advance(0.1, healthy=0) == []
    assert rig.sm.state is state


def test_accepted_ack_moves_to_decelerating(rig):
    rig.drive_to(S.MRM_REQUESTED)
    events = rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.DECELERATING))
    assert events == [HmiEvent(S.DECELERATING)]
    assert rig.sm.reason is Reason.ACCEPTED


@pytest.mark.parametrize("state", [S.MONITORING, S.SUSPECT, S.ALERT, S.VERIFICATION])
def test_accepted_ack_before_a_request_is_ignored(rig, state):
    if state is not S.MONITORING:
        rig.drive_to(state)
    assert rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.DECELERATING)) == []
    assert rig.sm.state is state


def test_nonce_ack_does_not_answer_the_request(rig):
    rig.drive_to(S.MRM_REQUESTED)
    assert rig.sm.on_ack(ack(AckStatus.NONCE_ISSUED, nonce=7)) == []
    assert rig.sm.state is S.MRM_REQUESTED


def test_stopped_carries_the_class_latched_at_the_request(rig):
    rig.drive_to(S.MRM_REQUESTED, event_class=EventClass.C2_SEIZURE)
    rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.DECELERATING))
    rig.advance(1.0, triggered=False, event_class=EventClass.C0_NORMAL)
    events = rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.STOPPED))
    assert events == [HmiEvent(S.STOPPED, first_aid=EventClass.C2_SEIZURE)]
    assert rig.sm.reason is Reason.STOPPED


def test_stopped_without_a_known_class_shows_the_uncertain_card(rig):
    rig.drive_to(S.DECELERATING)
    events = rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.STOPPED))
    assert events == [HmiEvent(S.STOPPED, first_aid=EventClass.C3_UNCERTAIN)]


def test_first_aid_is_set_only_at_stopped(rig):
    seen: list[HmiEvent] = []
    seen += rig.update(event_class=EventClass.C1_CARDIAC)
    for dwell in (SUSPECT_S, ALERT_S, VERIFICATION_S):
        seen += rig.advance(dwell, event_class=EventClass.C1_CARDIAC)
    seen += rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.DECELERATING))
    seen += rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.STOPPED))
    assert [e.state for e in seen] == [S.SUSPECT, S.ALERT, S.VERIFICATION, S.MRM_REQUESTED,
                                       S.DECELERATING, S.STOPPED]
    assert [e.first_aid for e in seen] == [None] * 5 + [EventClass.C1_CARDIAC]


@pytest.mark.parametrize(("status", "reason"), [
    (AckStatus.REJECTED, ReasonCode.BAD_PERMIT),
    (AckStatus.REJECTED, ReasonCode.SEQUENCE_NOT_OBSERVED),
    (AckStatus.DISTRUSTED, ReasonCode.DISTRUSTED),
])
def test_rejection_returns_to_monitoring_and_keeps_the_reason(rig, status, reason):
    rig.drive_to(S.MRM_REQUESTED)
    assert rig.sm.on_ack(ack(status, reason)) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.REJECTED
    assert rig.sm.reject_reason is reason
    rig.advance(5.0, triggered=False)
    assert rig.sm.reject_reason is reason


def test_reject_reason_is_none_until_a_rejection(rig):
    rig.drive_to(S.DECELERATING)
    assert rig.sm.reject_reason is None


def test_unanswered_request_waits_for_the_timeout(rig):
    rig.drive_to(S.MRM_REQUESTED)
    assert rig.advance(REQUEST_TIMEOUT_S - EPS) == []
    assert rig.sm.state is S.MRM_REQUESTED


def test_unanswered_request_gives_up_at_the_timeout(rig):
    rig.drive_to(S.MRM_REQUESTED)
    assert rig.advance(REQUEST_TIMEOUT_S) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.NO_ANSWER


@pytest.mark.parametrize("state", [S.MRM_REQUESTED, S.DECELERATING])
def test_cancel_reported_by_the_ecu_means_override(rig, state):
    rig.drive_to(state)
    assert rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.CANCELLED)) == [HmiEvent(S.OVERRIDE)]
    assert rig.sm.reason is Reason.ECU_CANCEL


def test_cancel_ack_outside_a_manoeuvre_is_ignored(rig):
    assert rig.sm.on_ack(ack(AckStatus.IDLE, mrm=MrmStatus.CANCELLED)) == []
    assert rig.sm.state is S.MONITORING


def override_rig() -> Rig:
    rig = Rig()
    rig.drive_to(S.DECELERATING)
    rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.CANCELLED))
    return rig


def test_override_cannot_trigger_during_its_hold():
    rig = override_rig()
    assert rig.advance(OVERRIDE_HOLD_S - EPS) == []
    assert rig.sm.state is S.OVERRIDE


def test_override_ends_after_its_hold():
    rig = override_rig()
    assert rig.advance(OVERRIDE_HOLD_S) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.RELEASED


def test_stopped_holds_until_the_ecu_goes_idle(rig):
    rig.drive_to(S.STOPPED)
    assert rig.advance(60.0) == []
    assert rig.sm.on_ack(ack(AckStatus.ACCEPTED, mrm=MrmStatus.STOPPED)) == []
    assert rig.sm.on_ack(ack(AckStatus.IDLE)) == [HmiEvent(S.MONITORING)]
    assert rig.sm.reason is Reason.RELEASED
