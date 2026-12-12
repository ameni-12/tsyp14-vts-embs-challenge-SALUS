"""Driver face features and their evolution over time. Pure: no camera, no OpenCV.

Per-frame features come from `camera.py` as a FaceObservation; `FaceTracker` turns the
stream into Evidence(Family.RESPONSIVENESS):
  NO_RESPONSE  eyes closed continuously for several seconds (not blinks)
  COLLAPSE     head dropped forward relative to the driver's own upright pose, sustained

Safety rule: a face out of frame, a dark cabin or stale frames lower `sqi` and force
`score` to 0. They never raise it.

Thresholds say where they come from; "UNVALIDATED" means set on synthetic sequences only.
"""

import math
from collections import deque
from dataclasses import dataclass

import numpy as np

from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Evidence, Hint

SOURCE = "webcam"

# MediaPipe Face Mesh / Face Landmarker indices (478-point topology), in EAR order p1..p6:
# outer corner, two upper-lid points, inner corner, two lower-lid points.
RIGHT_EYE = (33, 160, 158, 133, 153, 144)
LEFT_EYE = (362, 385, 387, 263, 373, 380)
FOREHEAD = 10
CHIN = 152

# Eye aspect ratio below which an eye counts as closed. Soukupova & Cech, "Real-Time Eye Blink
# Detection using Facial Landmarks" (CVWW 2016) report open-eye EAR ~0.25..0.35 and use
# thresholds around 0.2. Not calibrated per driver here.
EAR_CLOSED = 0.2
CLOSURE_WINDOW_S = 2.0  # sliding window for the closed fraction
# A blink lasts 100..400 ms (commonly cited physiology), so >= 80 % closed over 2 s is not
# blinking. PERCLOS (Wierwille 1994) uses 80 % lid closure over minutes for drowsiness; this
# is a shorter, stricter use of the same idea. UNVALIDATED for incapacitation.
CLOSED_FRACTION = 0.8
EYES_CLOSED_HOLD_S = 3.0  # score ramps 0 -> max over this after the closure is confirmed

HEAD_DROP_DEG = 25.0  # forward pitch beyond the driver's upright baseline. UNVALIDATED
HEAD_DROP_FACE_H = 0.5  # landmark-free: face centre moved down by half a face height. UNVALIDATED
HEAD_DROP_START_S = 1.0  # glances at the dashboard last about a second; ignore those
HEAD_DROP_FULL_S = 3.0
BASELINE_TAU_S = 30.0  # slow upright-pose baseline
BASELINE_MIN_FRAMES = 10

FACE_WINDOW_S = 2.0  # face-presence fraction is taken over this
STALE_S = 1.0  # newest frame older than this -> no signal
HISTORY_S = 10.0
LIGHT_RANGE = (30.0, 70.0)  # mean grey level: below 30 the face is unreadable. UNVALIDATED
LANDMARK_FREE_TRUST = 0.6  # Haar eye detection is a crude eye-state proxy
MIN_SQI_FOR_SCORE = 0.3  # below this the reading is not trusted enough to raise score
MAX_SCORE = 0.9


def eye_aspect_ratio(eye: np.ndarray) -> float:
    """EAR = (|p2-p6| + |p3-p5|) / (2 |p1-p4|) for six (x, y[, z]) points."""
    p = np.asarray(eye, dtype=float)
    if p.shape[0] != 6 or p.ndim != 2 or p.shape[1] < 2:
        raise ValueError(f"need 6 eye points, got shape {p.shape}")
    p = p[:, :2]
    width = float(np.linalg.norm(p[0] - p[3]))
    if width <= 1e-9 or not math.isfinite(width):
        return 0.0
    height = float(np.linalg.norm(p[1] - p[5]) + np.linalg.norm(p[2] - p[4]))
    return height / (2.0 * width)


def ear_from_mesh(landmarks: np.ndarray) -> float:
    """Mean EAR of both eyes from a 478-point landmark array (pixel or normalised coords)."""
    lm = np.asarray(landmarks, dtype=float)
    if lm.ndim != 2 or lm.shape[0] < 468 or lm.shape[1] < 2:
        raise ValueError(f"need a face mesh (>= 468 points), got shape {lm.shape}")
    return 0.5 * (eye_aspect_ratio(lm[list(RIGHT_EYE)]) + eye_aspect_ratio(lm[list(LEFT_EYE)]))


def head_pitch_deg(landmarks: np.ndarray) -> float:
    """Forward pitch from the chin-to-forehead line: 0 upright, positive when the head drops.

    Uses image y (down) and landmark z (smaller = closer to the camera). Absolute values
    depend on camera placement; the tracker only uses changes from the driver's baseline.
    """
    lm = np.asarray(landmarks, dtype=float)
    if lm.ndim != 2 or lm.shape[0] <= CHIN or lm.shape[1] < 3:
        raise ValueError(f"need 3D mesh landmarks, got shape {lm.shape}")
    dy = lm[CHIN, 1] - lm[FOREHEAD, 1]
    dz = lm[CHIN, 2] - lm[FOREHEAD, 2]
    return math.degrees(math.atan2(dz, dy))


def closure_fraction(times: np.ndarray, closed: np.ndarray, now: float, window_s: float) -> float:
    """Fraction of frames in (now - window_s, now] with the eyes closed."""
    t = np.asarray(times, dtype=float)
    c = np.asarray(closed, dtype=bool)
    inside = (t > now - window_s) & (t <= now)
    return float(c[inside].mean()) if inside.any() else 0.0


@dataclass(frozen=True)
class FaceObservation:
    """Features of one frame. Frames themselves never leave camera.py."""

    face: bool
    brightness: float  # mean grey level 0..255 of the frame
    ear: float | None = None  # from landmarks
    pitch_deg: float | None = None  # from landmarks
    eyes_closed: bool | None = None  # landmark-free proxy (no eyes detected in a face)
    face_cy: float | None = None  # landmark-free: face centre y in face heights


def _ramp(x: float, lo: float, hi: float) -> float:
    return float(np.clip((x - lo) / (hi - lo), 0.0, 1.0))


def _finite(x: float | None) -> float | None:
    return x if x is not None and math.isfinite(x) else None


class FaceTracker:
    def __init__(self, source: str = SOURCE) -> None:
        self.source = source
        self._hist: deque[tuple[float, bool, float, bool | None, bool]] = deque()
        self._last_t: float | None = None
        self._closed_since: float | None = None
        self._drop_since: float | None = None
        self._base_pitch: float | None = None
        self._base_cy: float | None = None
        self._base_n = 0
        self._landmarks = False

    def update(self, t: float, obs: FaceObservation) -> Evidence:
        if not math.isfinite(t) or (self._last_t is not None and t < self._last_t):
            return self.evaluate(self._last_t if self._last_t is not None else 0.0)
        closed = self._eye_state(obs)
        bright = _finite(obs.brightness)
        light_q = _ramp(bright, *LIGHT_RANGE) if bright is not None else 0.0
        self._hist.append((t, obs.face, light_q, closed, obs.ear is not None))
        while self._hist and self._hist[0][0] < t - HISTORY_S:
            self._hist.popleft()
        self._last_t = t
        dropped = self._head_dropped(obs) if obs.face and light_q > 0 else None
        return self._evaluate(t, dropped)

    def evaluate(self, now: float) -> Evidence:
        """Evidence without a new frame (stale check)."""
        return self._evaluate(now, None, fresh_frame=False)

    @staticmethod
    def _eye_state(obs: FaceObservation) -> bool | None:
        if not obs.face:
            return None
        ear = _finite(obs.ear)
        if ear is not None:
            return ear < EAR_CLOSED
        return obs.eyes_closed

    def _head_dropped(self, obs: FaceObservation) -> bool | None:
        pitch, cy = _finite(obs.pitch_deg), _finite(obs.face_cy)
        if pitch is not None:
            drop = self._base_pitch is not None and pitch - self._base_pitch >= HEAD_DROP_DEG
        elif cy is not None:
            drop = self._base_cy is not None and cy - self._base_cy >= HEAD_DROP_FACE_H
        else:
            return None
        if not drop and self._closed_since is None:
            self._learn_baseline(pitch, cy)
        return drop if self._base_n >= BASELINE_MIN_FRAMES else None

    def _learn_baseline(self, pitch: float | None, cy: float | None) -> None:
        a = 1.0 / max(1.0, min(self._base_n + 1.0, BASELINE_TAU_S * 15.0))
        if pitch is not None:
            p = float(np.clip(pitch, -90.0, 90.0))
            self._base_pitch = p if self._base_pitch is None else (1 - a) * self._base_pitch + a * p
        if cy is not None:
            c = float(np.clip(cy, -100.0, 100.0))
            self._base_cy = c if self._base_cy is None else (1 - a) * self._base_cy + a * c
        self._base_n += 1

    def _reset_events(self) -> None:
        self._closed_since = self._drop_since = None

    def _evaluate(self, now: float, dropped: bool | None, fresh_frame: bool = True) -> Evidence:
        if self._last_t is None or now - self._last_t > STALE_S or not self._hist:
            self._reset_events()
            return Evidence(Family.RESPONSIVENESS, self.source, now, 0.0, 0.0)
        recent = [h for h in self._hist if h[0] > now - FACE_WINDOW_S]
        face_frac = sum(h[1] for h in recent) / len(recent)
        light_q = float(np.median([h[2] for h in recent]))
        landmarks = any(h[4] for h in recent)
        sqi = face_frac * light_q * (1.0 if landmarks else LANDMARK_FREE_TRUST)
        newest = self._hist[-1]
        if sqi < MIN_SQI_FOR_SCORE or not newest[1]:
            self._reset_events()
            return Evidence(Family.RESPONSIVENESS, self.source, now, 0.0, sqi)

        eyes = [(h[0], h[3]) for h in recent if h[3] is not None]
        eye_score = 0.0
        # Judge closure only on a full window, so a blink at start-up is not "closed eyes".
        if eyes and eyes[-1][0] - eyes[0][0] >= 0.9 * CLOSURE_WINDOW_S:
            times, closed = zip(*eyes, strict=True)
            frac = closure_fraction(np.array(times), np.array(closed), now, CLOSURE_WINDOW_S)
            if frac >= CLOSED_FRACTION:
                self._closed_since = now if self._closed_since is None else self._closed_since
                eye_score = MAX_SCORE * _ramp(now - self._closed_since, 0.0, EYES_CLOSED_HOLD_S)
            else:
                self._closed_since = None
        else:
            self._closed_since = None

        head_score = 0.0
        if fresh_frame and dropped is not None:
            if not dropped:
                self._drop_since = None
            elif self._drop_since is None:
                self._drop_since = now
        if self._drop_since is not None:
            head_score = MAX_SCORE * _ramp(
                now - self._drop_since, HEAD_DROP_START_S, HEAD_DROP_FULL_S
            )

        score = max(eye_score, head_score)
        if score <= 0.0:
            hint = Hint.NONE
        elif head_score >= eye_score:
            hint = Hint.COLLAPSE
        else:
            hint = Hint.NO_RESPONSE
        return Evidence(Family.RESPONSIVENESS, self.source, now, score, sqi, hint)
