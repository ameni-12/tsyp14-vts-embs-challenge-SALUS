"""VEHICLE-family evidence from the mirrored 0x2A0 vehicle state."""

import pytest

from cabinguard.dms.vehicle_evidence import (
    NO_INPUT_FULL_S,
    NO_INPUT_ONSET_S,
    PEDAL_DEADBAND_PCT,
    STEER_DEADBAND_DEG,
    VehicleEvidence,
)
from cabinguard.protocol.ids import VEH_STATE_PERIOD_S, VEH_STATE_TIMEOUT_S, Family, VehFlag
from cabinguard.protocol.interfaces import Hint
from cabinguard.protocol.messages import VehState

T0 = 50.0


class Rig:
    def __init__(self) -> None:
        self.t = T0
        self.vehicle = VehicleEvidence(lambda: self.t)
        self.frames = 0

    def frame(self, speed=90.0, steering=0.0, accel=20, brake=0, flags=0) -> None:
        self.vehicle.on_state(VehState(speed, steering, accel, brake, flags))

    def cruise(self, seconds: float, **fields) -> None:
        """Feed steady frames at the bus rate, ending `seconds` after the current time."""
        start = self.t
        for i in range(1, round(seconds / VEH_STATE_PERIOD_S) + 1):
            self.t = start + i * VEH_STATE_PERIOD_S
            self.frame(**fields)


@pytest.fixture
def rig() -> Rig:
    rig = Rig()
    rig.frame()
    return rig


def test_no_frames_means_no_signal_not_an_emergency():
    evidence = VehicleEvidence(lambda: T0).evidence()
    assert (evidence.family, evidence.source) == (Family.VEHICLE, "can")
    assert (evidence.score, evidence.sqi, evidence.hint) == (0.0, 0.0, Hint.NONE)
    assert evidence.t == T0


def test_fresh_frames_are_full_quality(rig):
    assert rig.vehicle.evidence().sqi == 1.0
    assert rig.vehicle.evidence().score == 0.0


def test_score_stays_zero_through_the_onset_time(rig):
    rig.cruise(NO_INPUT_ONSET_S)
    assert rig.vehicle.evidence().score == 0.0


def test_score_rises_with_time_without_driver_input(rig):
    rig.cruise((NO_INPUT_ONSET_S + NO_INPUT_FULL_S) / 2)
    evidence = rig.vehicle.evidence()
    assert evidence.score == pytest.approx(0.5)
    assert evidence.hint is Hint.NONE


def test_score_is_full_and_hinted_after_long_inactivity(rig):
    rig.cruise(NO_INPUT_FULL_S)
    evidence = rig.vehicle.evidence()
    assert evidence.score == 1.0
    assert evidence.hint is Hint.NO_DRIVER_INPUT
    rig.cruise(10.0)
    assert rig.vehicle.evidence().score == 1.0


def test_first_frame_is_not_taken_for_driver_input(rig):
    assert rig.vehicle.last_input_t is None


@pytest.mark.parametrize("fields", [
    {"steering": STEER_DEADBAND_DEG},
    {"steering": -STEER_DEADBAND_DEG},
    {"accel": 20 + PEDAL_DEADBAND_PCT},
    {"accel": 20 - PEDAL_DEADBAND_PCT},
    {"brake": PEDAL_DEADBAND_PCT},
    {"flags": 1 << VehFlag.CANCEL_PRESSED},
])
def test_driver_input_resets_the_score_and_is_timestamped(rig, fields):
    rig.cruise(NO_INPUT_FULL_S)
    rig.t += VEH_STATE_PERIOD_S
    rig.frame(**fields)
    assert rig.vehicle.evidence().score == 0.0
    assert rig.vehicle.last_input_t == rig.t


@pytest.mark.parametrize("fields", [
    {"steering": STEER_DEADBAND_DEG - 0.1},
    {"accel": 20 + PEDAL_DEADBAND_PCT - 1},
    {"flags": 1 << VehFlag.HAZARDS_ON},
    {"speed": 80.0},
])
def test_noise_below_the_deadbands_is_not_driver_input(rig, fields):
    rig.cruise(NO_INPUT_FULL_S)
    rig.t += VEH_STATE_PERIOD_S
    rig.frame(**fields)
    assert rig.vehicle.evidence().score == 1.0
    assert rig.vehicle.last_input_t is None


def test_holding_a_new_position_counts_once_not_forever(rig):
    rig.t += VEH_STATE_PERIOD_S
    rig.frame(steering=10.0)
    moved_at = rig.t
    rig.cruise(NO_INPUT_FULL_S, steering=10.0)
    assert rig.vehicle.last_input_t == moved_at
    assert rig.vehicle.evidence().score == 1.0


def test_a_standing_vehicle_scores_zero(rig):
    rig.cruise(NO_INPUT_FULL_S * 2, speed=0.0, accel=0)
    evidence = rig.vehicle.evidence()
    assert (evidence.score, evidence.sqi) == (0.0, 1.0)


def test_inactivity_is_counted_from_when_the_vehicle_started_moving(rig):
    rig.cruise(NO_INPUT_FULL_S * 2, speed=0.0)
    rig.cruise(NO_INPUT_ONSET_S, speed=90.0)
    assert rig.vehicle.evidence().score == 0.0


def test_frames_count_until_the_timeout(rig):
    rig.cruise(NO_INPUT_FULL_S)
    rig.t += VEH_STATE_TIMEOUT_S
    assert rig.vehicle.evidence().sqi == 1.0


def test_a_gap_over_the_timeout_means_quality_zero(rig):
    rig.cruise(NO_INPUT_FULL_S)
    rig.t += VEH_STATE_TIMEOUT_S + 0.01
    evidence = rig.vehicle.evidence()
    assert (evidence.score, evidence.sqi, evidence.hint) == (0.0, 0.0, Hint.NONE)


def test_inactivity_is_counted_afresh_after_a_gap(rig):
    rig.cruise(NO_INPUT_FULL_S)
    rig.t += 5.0
    rig.frame()
    evidence = rig.vehicle.evidence()
    assert (evidence.score, evidence.sqi) == (0.0, 1.0)
    assert rig.vehicle.last_input_t is None


def test_speed_is_the_latest_reported(rig):
    assert VehicleEvidence(lambda: T0).speed_kmh is None
    rig.t += VEH_STATE_PERIOD_S
    rig.frame(speed=42.5)
    assert rig.vehicle.speed_kmh == 42.5
