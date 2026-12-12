import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Hint
from cabinguard.sensors.face import (
    LEFT_EYE,
    RIGHT_EYE,
    FaceObservation,
    FaceTracker,
    closure_fraction,
    ear_from_mesh,
    eye_aspect_ratio,
    head_pitch_deg,
)

FPS = 15.0


def eye(openness: float) -> np.ndarray:
    """Six EAR points p1..p6 for an eye 30 px wide, lids `openness` px apart."""
    h = openness / 2.0
    return np.array([[0, 0], [10, -h], [20, -h], [30, 0], [20, h], [10, h]], dtype=float)


def mesh(openness: float = 9.0, pitch_deg: float = 0.0) -> np.ndarray:
    pts = np.zeros((478, 3))
    for idx, x0 in ((RIGHT_EYE, 100.0), (LEFT_EYE, 160.0)):
        pts[list(idx), :2] = eye(openness) + [x0, 100.0]
    a = math.radians(pitch_deg)  # forehead (10) tips towards the camera (-z) when the head drops
    pts[10] = [130.0, 100.0 - 60.0 * math.cos(a), -60.0 * math.sin(a)]
    pts[152] = [130.0, 100.0 + 60.0 * math.cos(a), 60.0 * math.sin(a)]
    return pts


def test_eye_aspect_ratio_open_closed_and_degenerate():
    assert eye_aspect_ratio(eye(9.0)) == pytest.approx(0.3)
    assert eye_aspect_ratio(eye(1.5)) == pytest.approx(0.05)
    assert eye_aspect_ratio(np.zeros((6, 2))) == 0.0
    with pytest.raises(ValueError):
        eye_aspect_ratio(np.zeros((5, 2)))


def test_ear_from_mesh_averages_both_eyes():
    assert ear_from_mesh(mesh(9.0)) == pytest.approx(0.3)
    assert ear_from_mesh(mesh(1.5)) == pytest.approx(0.05)
    with pytest.raises(ValueError):
        ear_from_mesh(np.zeros((10, 3)))


@pytest.mark.parametrize("pitch", [-20.0, 0.0, 15.0, 35.0, 60.0])
def test_head_pitch_follows_forward_tilt(pitch):
    assert head_pitch_deg(mesh(pitch_deg=pitch)) == pytest.approx(pitch, abs=0.5)


def test_closure_fraction_over_a_window():
    t = np.arange(0, 10, 0.1)
    closed = t >= 7.0
    assert closure_fraction(t, closed, now=10.0, window_s=2.0) == pytest.approx(1.0)
    assert closure_fraction(t, closed, now=10.0, window_s=4.0) == pytest.approx(0.75, abs=0.03)
    assert closure_fraction(t, closed, now=5.0, window_s=2.0) == 0.0
    assert closure_fraction(t[:0], closed[:0], now=5.0, window_s=2.0) == 0.0


def obs_open(t: float, blink: bool = True) -> FaceObservation:
    blinking = blink and (t % 3.0) < 0.25  # 250 ms blink every 3 s
    return FaceObservation(
        face=True, brightness=120.0, ear=0.06 if blinking else 0.3, pitch_deg=5.0
    )


def drive(tracker, make, t_end, t0=0.0):
    out = []
    for k in range(int((t_end - t0) * FPS)):
        t = t0 + k / FPS
        out.append((t, tracker.update(t, make(t))))
    return out


def test_open_eyes_with_blinks_are_trusted_and_quiet():
    out = drive(FaceTracker(), obs_open, 40.0)
    assert all(e.family is Family.RESPONSIVENESS for _, e in out)
    assert max(e.score for _, e in out) < 0.05
    assert min(e.sqi for t, e in out if t > 3.0) > 0.7


def test_sustained_eye_closure_fires():
    def make(t):
        return obs_open(t) if t < 10.0 else FaceObservation(True, 120.0, ear=0.05, pitch_deg=5.0)

    out = drive(FaceTracker(), make, 25.0)
    assert max(e.score for t, e in out if t < 10.0) < 0.05
    assert max(e.score for t, e in out if t < 11.5) < 0.3
    late = [e for t, e in out if t > 16.0]
    assert min(e.score for e in late) > 0.8
    assert all(e.hint is Hint.NO_RESPONSE for e in late)


def test_long_blinks_and_short_glances_down_do_not_fire():
    def make(t):
        if (t % 4.0) < 0.6:  # slow 600 ms blinks
            return FaceObservation(True, 120.0, ear=0.05, pitch_deg=5.0)
        if 20.0 <= t < 21.0:  # glance at the dashboard
            return FaceObservation(True, 120.0, ear=0.25, pitch_deg=35.0)
        return obs_open(t, blink=False)

    out = drive(FaceTracker(), make, 40.0)
    assert max(e.score for _, e in out) < 0.3


def test_head_drop_fires_collapse():
    def make(t):
        return obs_open(t) if t < 15.0 else FaceObservation(True, 120.0, ear=0.2, pitch_deg=45.0)

    out = drive(FaceTracker(), make, 25.0)
    late = [e for t, e in out if t > 19.0]
    assert min(e.score for e in late) > 0.8
    assert all(e.hint is Hint.COLLAPSE for e in late)


def test_head_drop_from_face_box_without_landmarks():
    def make(t):
        cy = 1.0 if t < 15.0 else 1.8  # face centre moved down 0.8 face heights
        return FaceObservation(True, 120.0, eyes_closed=False, face_cy=cy)

    out = drive(FaceTracker(), make, 25.0)
    assert min(e.score for t, e in out if t > 19.0) > 0.8


@pytest.mark.parametrize(
    "bad",
    [
        FaceObservation(face=False, brightness=120.0),  # face out of frame
        FaceObservation(face=False, brightness=3.0),  # dark cabin
        FaceObservation(face=True, brightness=4.0, ear=0.05, pitch_deg=50.0),  # too dark to trust
    ],
)
def test_no_face_or_darkness_is_no_signal_never_emergency(bad):
    def make(t):
        return obs_open(t) if t < 10.0 else bad

    out = drive(FaceTracker(), make, 30.0)
    assert max(e.score for _, e in out) < 0.05
    assert max(e.sqi for t, e in out if t > 13.0) < 0.2


def test_closed_eyes_then_face_lost_drops_the_alarm():
    def make(t):
        if t < 10.0:
            return obs_open(t)
        if t < 20.0:
            return FaceObservation(True, 120.0, ear=0.05, pitch_deg=5.0)
        return FaceObservation(False, 120.0)

    out = drive(FaceTracker(), make, 30.0)
    assert max(e.score for t, e in out if t > 22.0) == 0.0


def test_stale_tracker_is_no_signal():
    tr = FaceTracker()
    drive(tr, obs_open, 5.0)
    ev = tr.evaluate(10.0)
    assert ev.sqi == 0.0 and ev.score == 0.0


def test_landmark_free_eye_readings_are_trusted_less():
    def haar(t):
        return FaceObservation(True, 120.0, eyes_closed=False, face_cy=1.0)

    lm = drive(FaceTracker(), obs_open, 10.0)[-1][1].sqi
    hc = drive(FaceTracker(), haar, 10.0)[-1][1].sqi
    assert hc < lm


finite = st.floats(allow_nan=False, allow_infinity=False, width=64)


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.booleans(),
            finite,
            st.none() | finite,
            st.none() | finite,
            st.none() | st.booleans(),
            st.none() | finite,
            st.floats(0.0, 2.0),
        ),
        min_size=1,
        max_size=60,
    )
)
def test_score_and_sqi_stay_in_range_for_arbitrary_observations(rows):
    tr = FaceTracker()
    t = 0.0
    for face, bright, ear, pitch, closed, cy, dt in rows:
        t += dt
        ev = tr.update(t, FaceObservation(face, bright, ear, pitch, closed, cy))
        assert 0.0 <= ev.score <= 1.0 and 0.0 <= ev.sqi <= 1.0
