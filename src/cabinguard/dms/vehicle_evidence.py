"""VEHICLE-family evidence from the mirrored vehicle state (0x2A0).

A moving car whose steering and pedals stop changing is a sign, never a proof: the score rises
with the time since the last driver input and needs a second family before anything happens.
When the frames stop the quality drops to 0, which means "no signal", not "emergency".
"""

from collections.abc import Callable

from cabinguard.protocol.ids import FAMILY_THRESHOLD, VEH_STATE_TIMEOUT_S, Family, VehFlag
from cabinguard.protocol.interfaces import Evidence, Hint
from cabinguard.protocol.messages import VehState

SOURCE = "can"
# Prototype values, to be tuned on recorded driving.
MOVING_KMH = 5.0  # below this the car counts as standing and the score is 0
STEER_DEADBAND_DEG = 1.5  # a change this large since the last input is a driver input
PEDAL_DEADBAND_PCT = 3
NO_INPUT_ONSET_S = 1.0  # inactivity shorter than this scores 0
NO_INPUT_FULL_S = 4.0  # inactivity this long scores 1


class VehicleEvidence:
    """Feed it every authenticated VehState; ask it for Evidence whenever fusion runs."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._last_frame_t: float | None = None
        self._reference: tuple[float, int, int] = (0.0, 0, 0)
        self._idle_since = 0.0
        self._moving = False
        self.last_input_t: float | None = None
        self.speed_kmh: float | None = None

    def on_state(self, state: VehState) -> None:
        now = self._clock()
        controls = (state.steering_deg, state.accel_pct, state.brake_pct)
        if self._last_frame_t is None or now - self._last_frame_t > VEH_STATE_TIMEOUT_S:
            # First frame, or first after a gap: nothing is known about what came before.
            self._reference = controls
            self._idle_since = now
            self._moving = False
        elif self._is_input(state):
            self._reference = controls
            self._idle_since = now
            self.last_input_t = now
        moving = state.speed_kmh > MOVING_KMH
        if moving and not self._moving:
            self._idle_since = now
        self._moving = moving
        self._last_frame_t = now
        self.speed_kmh = state.speed_kmh

    def evidence(self) -> Evidence:
        now = self._clock()
        if self._last_frame_t is None or now - self._last_frame_t > VEH_STATE_TIMEOUT_S:
            return Evidence(Family.VEHICLE, SOURCE, now, 0.0, 0.0)
        score = 0.0
        if self._moving:
            ramp = (now - self._idle_since - NO_INPUT_ONSET_S) / (NO_INPUT_FULL_S - NO_INPUT_ONSET_S)
            score = round(min(1.0, max(0.0, ramp)), 6)
        hint = Hint.NO_DRIVER_INPUT if score >= FAMILY_THRESHOLD else Hint.NONE
        return Evidence(Family.VEHICLE, SOURCE, now, score, 1.0, hint)

    def _is_input(self, state: VehState) -> bool:
        steering, accel, brake = self._reference
        return (abs(state.steering_deg - steering) >= STEER_DEADBAND_DEG
                or abs(state.accel_pct - accel) >= PEDAL_DEADBAND_PCT
                or abs(state.brake_pct - brake) >= PEDAL_DEADBAND_PCT
                or bool(state.flags & (1 << VehFlag.CANCEL_PRESSED)))
