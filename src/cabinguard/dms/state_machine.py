"""The DMS response state machine. No I/O: the caller feeds it decisions and ECU answers.

    MONITORING -> SUSPECT -> ALERT -> VERIFICATION -> MRM_REQUESTED -> DECELERATING -> STOPPED

DEGRADED (too few healthy sensor families, cannot trigger) and OVERRIDE (the ECU reports a
cancel) sit beside that path. Each call makes at most one transition and returns the HmiEvent
for it, so `reason` always explains the event just returned.
"""

from collections.abc import Callable
from enum import Enum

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
# Prototype values, not in the protocol: the ECU never sees them.
EVIDENCE_GAP_S = 1.0  # Layer A may drop out this long during ALERT / VERIFICATION
REQUEST_TIMEOUT_S = 1.0  # an unanswered request is abandoned (the nonce has expired by then)
OVERRIDE_HOLD_S = 10.0  # after a driver cancel, no new episode for this long

_S = SystemState
_BEFORE_REQUEST = frozenset({_S.MONITORING, _S.SUSPECT, _S.ALERT, _S.VERIFICATION})
_CANCELLABLE = frozenset({_S.SUSPECT, _S.ALERT, _S.VERIFICATION, _S.MRM_REQUESTED})


class Reason(Enum):
    """Why the last transition happened. Written to the event log; never a medical cause."""

    START = "start"
    LAYER_A = "layer_a"
    PERSISTED = "persisted"
    NO_RESPONSE = "no_response"
    VERIFIED = "verified"
    ACCEPTED = "accepted"
    STOPPED = "stopped"
    DRIVER_RESPONSE = "driver_response"
    EVIDENCE_CLEARED = "evidence_cleared"
    REJECTED = "rejected"
    NO_ANSWER = "no_answer"
    SENSORS_LOST = "sensors_lost"
    SENSORS_RESTORED = "sensors_restored"
    ECU_CANCEL = "ecu_cancel"
    RELEASED = "released"


class StateMachine:
    """`clock` returns monotonic seconds. `guard_s` lengthens ALERT and VERIFICATION so that an
    ECU sampling the 10 Hz status on its own clock still observes their full durations."""

    def __init__(self, clock: Callable[[], float], *, guard_s: float = 0.0) -> None:
        if guard_s < 0:
            raise ValueError("guard_s must not be negative")
        self._clock = clock
        self._guard_s = guard_s
        self.state = SystemState.MONITORING
        self.reason = Reason.START
        self.reject_reason: ReasonCode | None = None
        self.challenge_id = 0
        self._entered = clock()
        self._episode_start = self._entered
        self._gap_start: float | None = None
        self._event_class = EventClass.C3_UNCERTAIN

    def update(self, *, triggered: bool, healthy: int, response_t: float | None = None,
               event_class: EventClass = EventClass.C0_NORMAL,
               lost_sensor: str | None = None) -> list[HmiEvent]:
        """One evaluation of the fused evidence.

        triggered    Layer A says the driver is incapacitated
        healthy      number of sensor families that could take part in a trigger
        response_t   time of the latest driver response (HMI or vehicle controls), if any
        event_class  Layer B's current answer; latched when the request is made
        """
        now = self._clock()
        state = self.state
        if state in _BEFORE_REQUEST and healthy < MIN_FAMILIES:
            return self._go(_S.DEGRADED, Reason.SENSORS_LOST, lost_sensor=lost_sensor)
        if state is _S.DEGRADED:
            if healthy >= MIN_FAMILIES:
                return self._go(_S.MONITORING, Reason.SENSORS_RESTORED)
            return []
        if state in _CANCELLABLE and response_t is not None and response_t >= self._episode_start:
            return self._go(_S.MONITORING, Reason.DRIVER_RESPONSE)
        elapsed = now - self._entered
        if state is _S.MONITORING:
            if triggered:
                self._episode_start = now
                return self._go(_S.SUSPECT, Reason.LAYER_A)
        elif state is _S.SUSPECT:
            if not triggered:
                return self._go(_S.MONITORING, Reason.EVIDENCE_CLEARED)
            if elapsed >= SUSPECT_S:
                self.challenge_id += 1
                return self._go(_S.ALERT, Reason.PERSISTED, challenge_id=self.challenge_id)
        elif state in (_S.ALERT, _S.VERIFICATION):
            if self._gap_too_long(triggered, now):
                return self._go(_S.MONITORING, Reason.EVIDENCE_CLEARED)
            if state is _S.ALERT and elapsed >= ALERT_S + self._guard_s:
                return self._go(_S.VERIFICATION, Reason.NO_RESPONSE,
                                challenge_id=self.challenge_id)
            if state is _S.VERIFICATION and elapsed >= VERIFICATION_S + self._guard_s:
                self._event_class = event_class
                return self._go(_S.MRM_REQUESTED, Reason.VERIFIED)
        elif state is _S.MRM_REQUESTED and elapsed >= REQUEST_TIMEOUT_S:
            return self._go(_S.MONITORING, Reason.NO_ANSWER)
        elif state is _S.OVERRIDE and elapsed >= OVERRIDE_HOLD_S:
            return self._go(_S.MONITORING, Reason.RELEASED)
        return []

    def on_ack(self, ack: MrmAck) -> list[HmiEvent]:
        """An authenticated 0x0F1 from the ECU. Answers count only while a request is open."""
        state = self.state
        if state in (_S.MRM_REQUESTED, _S.DECELERATING) and ack.mrm_status is MrmStatus.CANCELLED:
            return self._go(_S.OVERRIDE, Reason.ECU_CANCEL)
        if state is _S.MRM_REQUESTED:
            if ack.status is AckStatus.ACCEPTED:
                return self._go(_S.DECELERATING, Reason.ACCEPTED)
            if ack.status in (AckStatus.REJECTED, AckStatus.DISTRUSTED):
                self.reject_reason = ack.reason
                return self._go(_S.MONITORING, Reason.REJECTED)
        elif state is _S.DECELERATING and ack.mrm_status is MrmStatus.STOPPED:
            first_aid = self._event_class
            if first_aid is EventClass.C0_NORMAL:
                first_aid = EventClass.C3_UNCERTAIN
            return self._go(_S.STOPPED, Reason.STOPPED, first_aid=first_aid)
        elif (state is _S.STOPPED and ack.status is AckStatus.IDLE
              and ack.mrm_status is MrmStatus.NONE):
            return self._go(_S.MONITORING, Reason.RELEASED)
        return []

    def _gap_too_long(self, triggered: bool, now: float) -> bool:
        if triggered:
            self._gap_start = None
            return False
        if self._gap_start is None:
            self._gap_start = now
        return now - self._gap_start >= EVIDENCE_GAP_S

    def _go(self, state: SystemState, reason: Reason, **fields) -> list[HmiEvent]:
        self.state = state
        self.reason = reason
        self._entered = self._clock()
        self._gap_start = None
        return [HmiEvent(state, **fields)]
