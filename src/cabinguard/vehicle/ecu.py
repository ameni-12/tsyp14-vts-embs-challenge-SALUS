"""The ADAS ECU: decides whether a stop request from the DMS is obeyed.

It is the last line of defence, so it assumes the DMS can be compromised or replayed. It trusts
only what it authenticated and timed itself: the tag and freshness of each frame, the ALERT and
VERIFICATION states it watched go by on its own clock, a nonce it drew, and the driver inputs it
reads on the chassis. Pure logic: frames in, frames out, time from an injected clock.
"""

import secrets
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass

import can

from cabinguard.protocol.bus import is_plain_data_frame
from cabinguard.protocol.ids import (
    ACK_PERIOD_S,
    ALERT_S,
    DECEL_CAP_DMS2,
    FAILURE_WINDOW_S,
    MAX_FAILURES,
    NONCE_LIFETIME_S,
    STATUS_PERIOD_S,
    STATUS_TIMEOUT_S,
    VERIFICATION_S,
    AckStatus,
    CanId,
    MrmStatus,
    ReasonCode,
    RequestType,
    SystemState,
)
from cabinguard.protocol.messages import DmsStatus, MrmAck, MrmRequest
from cabinguard.protocol.permit import check_permit
from cabinguard.protocol.secure_frame import FrameError, Receiver, Reject, Sender

Frame = tuple[int, bytes]

# The ECU samples the DMS state at 10 Hz, so a state that lasted its full time can look one
# status period short; a second period covers scheduling jitter. Anything shorter is refused.
SEQUENCE_TOLERANCE_S = 2 * STATUS_PERIOD_S

# What counts as the driver acting, judged over the last DRIVER_INPUT_WINDOW_S seconds.
# A pedal held steady or released is not counted: a slumped driver's foot does both.
DRIVER_INPUT_WINDOW_S = 1.0
BRAKE_INPUT_PCT = 5
ACCEL_RISE_INPUT_PCT = 10
STEERING_INPUT_DEG = 5.0

# Refusals that count towards MAX_FAILURES. Only a request that passed the tag and freshness
# checks can count: it came from a key holder, so a wrong one means the DMS itself is broken or
# compromised. Forged and replayed frames are refused and tallied in `counts` but never counted
# here, otherwise anyone on the bus could switch the safety function off with three bad frames.
COUNTED_REFUSALS = frozenset({
    ReasonCode.BAD_PERMIT, ReasonCode.NONCE_EXPIRED, ReasonCode.SEQUENCE_NOT_OBSERVED,
    ReasonCode.DECEL_LIMIT,
})

STANDSTILL_KMH = 0.05
CANCEL_REPORT_S = 2.0  # how long CANCELLED is reported before the ECU returns to idle
_EPS = 1e-6


@dataclass(frozen=True)
class StopCommand:
    """What the ECU asks of the brakes. decel_ms2 is already capped by the ECU."""

    active: bool
    decel_ms2: float


class _WarningSequence:
    """ALERT then VERIFICATION, in that order, timed on the ECU's clock."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._alert_start: float | None = None
        self._alert_s: float | None = None
        self._verification_start: float | None = None
        self._verification_s: float | None = None

    def observe(self, previous: SystemState | None, state: SystemState, now: float) -> None:
        if state is SystemState.ALERT:
            if previous is not SystemState.ALERT:
                self.reset()
                self._alert_start = now
        elif state is SystemState.VERIFICATION:
            if previous is SystemState.ALERT and self._alert_start is not None:
                self._alert_s = now - self._alert_start
                self._verification_start = now
            elif previous is not SystemState.VERIFICATION:
                self.reset()  # verification without the alert before it
        elif state is SystemState.MRM_REQUESTED and previous in (
            SystemState.VERIFICATION, SystemState.MRM_REQUESTED,
        ):
            # Freeze the verification time: statuses sent after it must not pad it out.
            if self._verification_start is not None and self._verification_s is None:
                self._verification_s = now - self._verification_start
        else:
            self.reset()

    def observed(self, now: float) -> bool:
        if self._alert_s is None or self._verification_start is None:
            return False
        verification_s = self._verification_s
        if verification_s is None:
            verification_s = now - self._verification_start
        return (self._alert_s >= ALERT_S - SEQUENCE_TOLERANCE_S - _EPS
                and verification_s >= VERIFICATION_S - SEQUENCE_TOLERANCE_S - _EPS)


class _DriverActivity:
    """Has the driver braked, steered, pressed further on the accelerator or pressed cancel?"""

    def __init__(self) -> None:
        self._history: deque[tuple[float, int, float]] = deque()
        self._last_input: float | None = None

    def observe(self, now: float, accel_pct: int, brake_pct: int, steering_deg: float,
                cancel: bool) -> None:
        self._history.append((now, accel_pct, steering_deg))
        while self._history[0][0] < now - DRIVER_INPUT_WINDOW_S:
            self._history.popleft()
        steering = [s for _, _, s in self._history]
        acting = (
            cancel
            or brake_pct >= BRAKE_INPUT_PCT
            or accel_pct - min(a for _, a, _ in self._history) >= ACCEL_RISE_INPUT_PCT
            or max(steering) - min(steering) >= STEERING_INPUT_DEG
        )
        if acting:
            self._last_input = now

    def active(self, now: float) -> bool:
        return self._last_input is not None and now - self._last_input <= DRIVER_INPUT_WINDOW_S


class AdasEcu:
    def __init__(self, key: bytes, *, trip: int, clock: Callable[[], float] = time.monotonic,
                 status_rx: Receiver | None = None, request_rx: Receiver | None = None) -> None:
        """status_rx / request_rx: receivers that resume from a persisted trip, so that frames
        recorded before a restart stay stale. Without them the ECU starts with no memory."""
        self._key = key
        self._clock = clock
        self._status_rx = status_rx or Receiver(key, CanId.DMS_STATUS)
        self._request_rx = request_rx or Receiver(key, CanId.MRM_REQUEST)
        self._ack_tx = Sender(key, CanId.MRM_ACK, trip=trip)

        self._sequence = _WarningSequence()
        self._previous_state: SystemState | None = None
        self._last_status: float | None = None
        self.dms_lost = False

        self._nonce: int | None = None
        self._nonce_expiry = 0.0
        self._failures: deque[float] = deque()
        self.distrusted = False

        self.mrm_status = MrmStatus.NONE
        self._decel_dms2 = 0
        self._accepted_nonce = 0
        self._answered: tuple[MrmRequest, AckStatus, ReasonCode, int] | None = None
        self._cancel_report_until = 0.0

        self._driver = _DriverActivity()
        self._next_ack = 0.0
        # For the benchmark: request verdicts by ReasonCode name (BAD_TAG and STALE included),
        # plus status_bad_tag, status_stale, status_malformed, frame_type, dms_lost, cancelled.
        self.counts: Counter[str] = Counter()

    # --- outputs -------------------------------------------------------------------------------

    @property
    def command(self) -> StopCommand:
        if not self._stopping:
            return StopCommand(False, 0.0)
        # The ECU's own cap, whatever the request said.
        return StopCommand(True, min(self._decel_dms2, DECEL_CAP_DMS2) / 10)

    @property
    def dms_seen(self) -> bool:
        """Has any authentic, fresh status ever arrived?"""
        return self._last_status is not None

    @property
    def failure_count(self) -> int:
        self._prune_failures(self._clock())
        return len(self._failures)

    @property
    def _stopping(self) -> bool:
        return self.mrm_status in (MrmStatus.DECELERATING, MrmStatus.STOPPED)

    # --- inputs --------------------------------------------------------------------------------

    def on_message(self, msg: can.Message) -> list[Frame]:
        """Feed one frame as it came off the chassis bus."""
        return self.on_frame(msg.arbitration_id, bytes(msg.data),
                             plain=is_plain_data_frame(msg))

    def on_frame(self, can_id: int, data: bytes, *, plain: bool = True) -> list[Frame]:
        """Feed one frame; returns the frames to send in answer.

        plain: False for an extended-ID, remote or error frame. Such a lookalike of a protected
        ID is dropped before anything reads it, counted, and never answered.
        """
        if can_id not in (CanId.DMS_STATUS, CanId.MRM_REQUEST):
            return []
        if not plain:
            self.counts["frame_type"] += 1
            return []
        if can_id == CanId.DMS_STATUS:
            return self._on_status(bytes(data))
        if can_id == CanId.MRM_REQUEST:
            return self._on_request(bytes(data))
        return []

    def on_vehicle(self, *, speed_kmh: float, accel_pct: int, brake_pct: int,
                   steering_deg: float, cancel: bool) -> list[Frame]:
        """Feed the chassis signals the ECU reads itself: speed and the driver's controls."""
        now = self._clock()
        self._driver.observe(now, accel_pct, brake_pct, steering_deg, cancel)
        if cancel and self._stopping:
            self.mrm_status = MrmStatus.CANCELLED
            self._cancel_report_until = now + CANCEL_REPORT_S
            if self._answered is not None:  # a repeat of the old request must not restart the stop
                self._answered = (self._answered[0], AckStatus.REJECTED, ReasonCode.DRIVER_INPUT, 0)
            self._decel_dms2 = 0
            self.counts["cancelled"] += 1
            return [self._ack(AckStatus.IDLE, ReasonCode.OK)]
        if self.mrm_status is MrmStatus.DECELERATING and speed_kmh <= STANDSTILL_KMH:
            self.mrm_status = MrmStatus.STOPPED
            return [self._ack(AckStatus.ACCEPTED, self._progress_reason(), self._accepted_nonce)]
        return []

    def tick(self) -> list[Frame]:
        """Call often (every 10 ms or so): timeouts and the 10 Hz answer during an event."""
        now = self._clock()
        out: list[Frame] = []
        silent = self._last_status is not None and now - self._last_status > STATUS_TIMEOUT_S
        if silent and not self.dms_lost:
            # Flag it and forget the warning: silence is never a reason to brake.
            self.dms_lost = True
            self._sequence.reset()
            self._previous_state = None
            self._nonce = None
            self.counts["dms_lost"] += 1
            status = AckStatus.ACCEPTED if self._stopping else AckStatus.IDLE
            out.append(self._ack(status, ReasonCode.DMS_LOST,
                                 self._accepted_nonce if self._stopping else 0))
        if self._nonce is not None and now > self._nonce_expiry:
            self._nonce = None
        if self.mrm_status is MrmStatus.CANCELLED and now >= self._cancel_report_until:
            self.mrm_status = MrmStatus.NONE
        if now >= self._next_ack - _EPS:
            late = now - self._next_ack
            periodic = self._periodic()
            if periodic is not None:
                out.append(periodic)
            self._next_ack = self._next_ack + ACK_PERIOD_S if late < ACK_PERIOD_S else now + ACK_PERIOD_S
        return out

    # --- 0x1A0 status --------------------------------------------------------------------------

    def _on_status(self, data: bytes) -> list[Frame]:
        now = self._clock()
        try:
            payload = self._status_rx.open(data)
        except FrameError as exc:
            if exc.reason is Reject.STALE:
                self.counts["status_stale"] += 1
                return []
            self.counts["status_bad_tag"] += 1  # anyone can forge one: no answer, no penalty
            return []
        try:
            status = DmsStatus.unpack(payload)
        except ValueError:  # authentic but not a state this ECU knows: no evidence of anything
            self.counts["status_malformed"] += 1
            self._sequence.reset()
            self._previous_state = None
            self._nonce = None
            return []

        self._last_status = now
        self.dms_lost = False
        previous, self._previous_state = self._previous_state, status.state
        self._sequence.observe(previous, status.state, now)
        if status.state not in (SystemState.VERIFICATION, SystemState.MRM_REQUESTED):
            self._nonce = None  # the event ended without a request: revoke the nonce
        entered_verification = (status.state is SystemState.VERIFICATION
                                and previous is not SystemState.VERIFICATION)
        if not entered_verification or self._stopping:
            return []
        if self.distrusted:
            return [self._ack(AckStatus.DISTRUSTED, ReasonCode.DISTRUSTED)]
        self._nonce = secrets.randbelow(0xFFFFFFFF) + 1  # 1..2^32-1; 0 means "no nonce" on the wire
        self._nonce_expiry = now + NONCE_LIFETIME_S
        self._answered = None
        return [self._ack(AckStatus.NONCE_ISSUED, ReasonCode.OK, self._nonce)]

    # --- 0x0F0 request -------------------------------------------------------------------------

    def _on_request(self, data: bytes) -> list[Frame]:
        now = self._clock()
        if self.distrusted:
            return [self._verdict(AckStatus.DISTRUSTED, ReasonCode.DISTRUSTED)]
        try:
            payload = self._request_rx.open(data)
        except FrameError as exc:
            reason = ReasonCode.STALE if exc.reason is Reject.STALE else ReasonCode.BAD_TAG
            return [self._verdict(AckStatus.REJECTED, reason)]
        # From here on the frame is authentic and fresh: it came from a holder of the key.
        try:
            request = MrmRequest.unpack(payload)
        except ValueError:
            request = None
        if request is None or request.request_type is not RequestType.MRM_STOP:
            return [self._refuse(ReasonCode.BAD_PERMIT, now)]
        if self._answered is not None and request == self._answered[0]:
            # The DMS repeats until it hears the answer: say the same thing again, change nothing.
            _, status, reason, nonce = self._answered
            return [self._ack(status, reason, nonce)]

        reason, nonce = self._judge(request, now)
        if reason is not ReasonCode.OK:
            self._answered = (request, AckStatus.REJECTED, reason, 0)
            return [self._refuse(reason, now)]
        self.mrm_status = MrmStatus.DECELERATING
        self._decel_dms2 = request.decel_limit_dms2
        self._accepted_nonce = nonce
        self._sequence.reset()  # the next stop needs a warning of its own
        self._answered = (request, AckStatus.ACCEPTED, ReasonCode.OK, nonce)
        return [self._verdict(AckStatus.ACCEPTED, ReasonCode.OK, nonce)]

    def _judge(self, request: MrmRequest, now: float) -> tuple[ReasonCode, int]:
        """The checks on an authentic request, in order. Returns OK and the nonce it used up."""
        if not self._sequence.observed(now):
            return ReasonCode.SEQUENCE_NOT_OBSERVED, 0
        if self._nonce is None or now > self._nonce_expiry:
            self._nonce = None
            return ReasonCode.NONCE_EXPIRED, 0
        nonce, self._nonce = self._nonce, None  # single use, whatever the outcome
        if not check_permit(self._key, request.permit, nonce=nonce,
                            request_type=request.request_type,
                            decel_limit_dms2=request.decel_limit_dms2,
                            accel_inhibit=request.accel_inhibit):
            return ReasonCode.BAD_PERMIT, 0
        if not 1 <= request.decel_limit_dms2 <= DECEL_CAP_DMS2:
            return ReasonCode.DECEL_LIMIT, 0
        if self._driver.active(now):
            return ReasonCode.DRIVER_INPUT, 0
        return ReasonCode.OK, nonce

    # --- helpers -------------------------------------------------------------------------------

    def _prune_failures(self, now: float) -> None:
        while self._failures and now - self._failures[0] > FAILURE_WINDOW_S:
            self._failures.popleft()

    def _refuse(self, reason: ReasonCode, now: float) -> Frame:
        """Refuse an authentic request; the reasons that show a faulty DMS count towards distrust."""
        if reason in COUNTED_REFUSALS:
            self._failures.append(now)
            self._prune_failures(now)
            if len(self._failures) >= MAX_FAILURES:
                self.distrusted = True
                self._nonce = None
        status = AckStatus.DISTRUSTED if self.distrusted else AckStatus.REJECTED
        return self._verdict(status, reason)

    def _verdict(self, status: AckStatus, reason: ReasonCode, nonce: int = 0) -> Frame:
        self.counts[reason.name] += 1
        return self._ack(status, reason, nonce)

    def _progress_reason(self) -> ReasonCode:
        return ReasonCode.DMS_LOST if self.dms_lost else ReasonCode.OK

    def _periodic(self) -> Frame | None:
        if self._stopping:
            return self._seal(AckStatus.ACCEPTED, self._progress_reason(), self._accepted_nonce)
        if self._nonce is not None:
            return self._seal(AckStatus.NONCE_ISSUED, ReasonCode.OK, self._nonce)
        if self.mrm_status is MrmStatus.CANCELLED:
            return self._seal(AckStatus.IDLE, ReasonCode.OK, 0)
        return None

    def _ack(self, status: AckStatus, reason: ReasonCode, nonce: int = 0) -> Frame:
        """An answer sent at once; the 10 Hz repeat then waits one full period."""
        self._next_ack = self._clock() + ACK_PERIOD_S
        return self._seal(status, reason, nonce)

    def _seal(self, status: AckStatus, reason: ReasonCode, nonce: int) -> Frame:
        ack = MrmAck(status, reason, self.mrm_status, nonce)
        return int(CanId.MRM_ACK), self._ack_tx.seal(ack.pack())
