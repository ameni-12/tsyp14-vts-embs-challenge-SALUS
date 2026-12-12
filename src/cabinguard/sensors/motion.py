"""Steering-wheel motion from the phone's accelerometer (and gyroscope when present).

Two signs, both reported as Family.MOTION:
  RHYTHMIC_MOTION  sustained narrow-band 3..8 Hz shaking transmitted through the hands
  COLLAPSE         a sudden change of orientation followed by stillness (no hands)

Safety rule: missing data, too low a sample rate or acceleration without gravity lower
`sqi`; they never raise `score`.

Thresholds: each says where it comes from. "UNVALIDATED" means it was set on the
synthetic model in `synth.py`, not on recordings of real drivers or real seizures.
"""

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, sosfiltfilt

from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Evidence, Hint, SampleBatch
from cabinguard.sensors.window import SampleWindow

SOURCE = "phone_imu"
ACC = ("ax", "ay", "az")
GYRO = ("gx", "gy", "gz")

BUFFER_S = 10.0  # history kept: pre-event orientation + transition + stillness
STALE_S = 1.0  # newest sample older than this at evaluation time -> no signal
MIN_FS_HZ = 20.0  # Nyquist for the 8 Hz band edge with margin
MIN_DATA_S = 1.0  # less contiguous data than this -> no signal
GRAVITY_RANGE = (6.0, 14.0)  # |mean acc| outside this: gravity is not in the signal

# Rhythmic motion. The 3..8 Hz band is from the task specification (pathological tremor and
# clonic jerking are commonly quoted in this range). Amplitude transmitted to a wheel-mounted
# phone is unknown: the RMS and dominance limits are UNVALIDATED.
RHYTHM_BAND_HZ = (3.0, 8.0)
RHYTHM_WINDOW_S = 3.0  # analysis window, ~9 cycles at 3 Hz
RHYTHM_RMS_MIN = 0.6  # m/s^2 band RMS over all axes; synthetic road vibration gives ~0.15
RHYTHM_DOMINANCE_MIN = 0.4  # share of 1..20 Hz power within +-0.5 Hz of the peak (narrowband)
RHYTHM_PEAK_HALF_WIDTH_HZ = 0.5
RHYTHM_HOLD_S = 3.0  # "sustained over a few seconds": score ramps 0 -> max over this

# Collapse. All UNVALIDATED.
GRAVITY_SMOOTH_S = 0.25  # moving average that separates orientation from vibration
COLLAPSE_ANGLE_DEG = 30.0  # orientation change between before and after
TRANSITION_S = 1.0  # the change must complete within this ("sudden")
PRE_S = 1.0  # orientation before the change is averaged over this
STILL_S = 3.0  # stillness needed after the change
STILL_HOLD_S = 1.0  # once latched, the last this-many seconds must stay still
STILL_GYRO_RAD_S = 0.1  # ~6 deg/s smoothed rotation rate; synthetic lane keeping is ~0.17 rms
STILL_ANGLE_GYRO_DEG = 15.0  # with a gyroscope: orientation guard
STILL_ANGLE_ACC_DEG = 10.0  # accelerometer only: braking/cornering tilt gravity a few degrees

# Normal steering returns to the centre; a slumped driver leaves the wheel off-centre. The
# centre is a slow average of orientation while driving. UNVALIDATED.
CENTRE_TAU_S = 20.0  # time constant of the centre estimate
OFF_CENTRE_GYRO_DEG = 20.0  # still orientation this far from the centre (gravity angle)
OFF_CENTRE_ACC_DEG = 30.0  # accelerometer only: stillness is less certain, ask for more
CENTRE_MIN_S = 5.0  # no collapse decision before this much orientation history
CENTRE_RESET_GAP_S = 10.0  # a dropout longer than this forgets the centre (phone may have moved)

MAX_SCORE = 0.9  # leave headroom: one phone alone is never certainty


def _ramp(x: float, lo: float, hi: float) -> float:
    return float(np.clip((x - lo) / (hi - lo), 0.0, 1.0))


def _angle_deg(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Angle between unit vectors (rows of a, b broadcast)."""
    return np.degrees(np.arccos(np.clip(np.sum(a * b, axis=-1), -1.0, 1.0)))


def _unit(v: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(norm > 1e-9, norm, 1.0)


def rhythm_features(acc: np.ndarray, fs: float) -> tuple[float, float, float]:
    """(3..8 Hz band RMS over all axes, peak dominance, peak frequency) for an (n, 3) window."""
    n = acc.shape[0]
    if n < 8 or fs < MIN_FS_HZ:
        return 0.0, 0.0, 0.0
    x = acc - acc.mean(axis=0)
    sos = butter(4, RHYTHM_BAND_HZ, btype="band", fs=fs, output="sos")
    band = sosfiltfilt(sos, x, axis=0)
    rms = float(np.sqrt(np.sum(band.var(axis=0))))
    nfft = max(1024, 1 << int(np.ceil(np.log2(n))))
    spec = np.sum(np.abs(np.fft.rfft(x * np.hanning(n)[:, None], nfft, axis=0)) ** 2, axis=1)
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    wide = (freqs >= 1.0) & (freqs <= min(20.0, 0.45 * fs))
    total = float(spec[wide].sum())
    inband = (freqs >= RHYTHM_BAND_HZ[0]) & (freqs <= RHYTHM_BAND_HZ[1])
    if total <= 0.0 or not np.isfinite(total):
        return rms if np.isfinite(rms) else 0.0, 0.0, 0.0
    peak = float(freqs[inband][np.argmax(spec[inband])])
    near = np.abs(freqs - peak) <= RHYTHM_PEAK_HALF_WIDTH_HZ
    return rms, float(spec[near & wide].sum() / total), peak


def still_duration(grav: np.ndarray, gyro: np.ndarray | None, fs: float) -> float:
    """Seconds at the end of the window during which the wheel has not moved."""
    k = max(1, int(0.5 * fs))
    final = _unit(grav[-k:].mean(axis=0))
    angle = _angle_deg(grav, final)
    if gyro is None:
        still = angle < STILL_ANGLE_ACC_DEG
    else:
        rate = uniform_filter1d(np.linalg.norm(gyro, axis=1), max(1, int(GRAVITY_SMOOTH_S * fs)))
        still = (rate < STILL_GYRO_RAD_S) & (angle < STILL_ANGLE_GYRO_DEG)
    moving = np.flatnonzero(~still)
    first_still = int(moving[-1]) + 1 if len(moving) else 0
    return (len(grav) - first_still) / fs


def orientation_change_deg(grav: np.ndarray, fs: float, still_s: float) -> float:
    """Angle between the orientation just before a stillness span and during it."""
    n = len(grav)
    still_start = n - int(still_s * fs)
    pre_end = still_start - int(TRANSITION_S * fs)
    pre_start = pre_end - int(PRE_S * fs)
    if pre_start < 0 or still_start >= n:
        return 0.0
    before = _unit(grav[pre_start:pre_end].mean(axis=0))
    during = _unit(grav[still_start:].mean(axis=0))
    return float(_angle_deg(before, during))


class MotionProcessor:
    """Streaming wheel-motion analysis: push `imu` batches, evaluate about twice a second."""

    def __init__(self, source: str = SOURCE) -> None:
        self.source = source
        self._win = SampleWindow("imu", ACC, BUFFER_S, optional=GYRO)
        self._rhythm_since: float | None = None
        self._collapsed = False
        self._centre: np.ndarray | None = None
        self._centre_s = 0.0
        self._centre_t: float | None = None

    def push(self, batch: SampleBatch) -> None:
        restarts = self._win.restarts
        if self._win.push(batch) and self._win.restarts != restarts:
            self._reset()
            if self._win.last_gap_s > CENTRE_RESET_GAP_S:
                self._centre, self._centre_s, self._centre_t = None, 0.0, None

    def _reset(self) -> None:
        self._rhythm_since = None
        self._collapsed = False

    def _evidence(self, now: float, score: float, sqi: float, hint: Hint = Hint.NONE) -> Evidence:
        return Evidence(Family.MOTION, self.source, now, score, sqi, hint)

    def evaluate(self, now: float) -> Evidence:
        win = self._win
        if not win.fresh(now, STALE_S) or win.fs < MIN_FS_HZ or win.duration_s < MIN_DATA_S:
            self._reset()
            return self._evidence(now, 0.0, 0.0)
        fs = win.fs
        acc = np.clip(np.stack([win.data[k] for k in ACC], axis=1), -1e3, 1e3)
        gyro = None
        if all(k in win.data for k in GYRO):
            gyro = np.clip(np.stack([win.data[k] for k in GYRO], axis=1), -1e3, 1e3)
        t = float(win.end_t or now)
        sqi = _ramp(win.duration_s, MIN_DATA_S, RHYTHM_WINDOW_S)
        if gyro is None:
            sqi *= 0.8  # orientation from the accelerometer alone is noisier

        rhythm_score = self._rhythm(acc[-int(RHYTHM_WINDOW_S * fs) :], fs, t)

        gravity_ok = GRAVITY_RANGE[0] <= float(np.linalg.norm(acc.mean(axis=0))) <= GRAVITY_RANGE[1]
        if not gravity_ok:
            self._collapsed = False
            return self._evidence(now, rhythm_score, 0.5 * sqi, self._hint(rhythm_score, False))
        collapsed = self._collapse(acc, gyro, fs, t)
        if collapsed:
            return self._evidence(now, MAX_SCORE, sqi, Hint.COLLAPSE)
        return self._evidence(now, rhythm_score, sqi, self._hint(rhythm_score, False))

    @staticmethod
    def _hint(rhythm_score: float, collapsed: bool) -> Hint:
        if collapsed:
            return Hint.COLLAPSE
        return Hint.RHYTHMIC_MOTION if rhythm_score > 0.0 else Hint.NONE

    def _rhythm(self, acc: np.ndarray, fs: float, t: float) -> float:
        if acc.shape[0] < int(0.9 * RHYTHM_WINDOW_S * fs):
            self._rhythm_since = None
            return 0.0
        rms, dominance, _ = rhythm_features(acc, fs)
        if rms < RHYTHM_RMS_MIN or dominance < RHYTHM_DOMINANCE_MIN:
            self._rhythm_since = None
            return 0.0
        if self._rhythm_since is None:
            # The window already shows RHYTHM_WINDOW_S of shaking, but count from now.
            self._rhythm_since = t
        return MAX_SCORE * _ramp(t - self._rhythm_since, 0.0, RHYTHM_HOLD_S)

    def _update_centre(self, grav: np.ndarray, fs: float, t: float) -> None:
        recent = _unit(grav[-max(1, int(0.5 * fs)) :].mean(axis=0))
        if self._centre is None or self._centre_t is None:
            self._centre, self._centre_s = recent, 0.0
        else:
            dt = float(np.clip(t - self._centre_t, 0.0, 1.0))
            a = dt / CENTRE_TAU_S
            self._centre = _unit((1.0 - a) * self._centre + a * recent)
            self._centre_s += dt
        self._centre_t = t

    def _collapse(self, acc: np.ndarray, gyro: np.ndarray | None, fs: float, t: float) -> bool:
        grav = _unit(uniform_filter1d(acc, max(1, int(GRAVITY_SMOOTH_S * fs)), axis=0))
        still_s = still_duration(grav, gyro, fs)
        if self._collapsed:
            self._collapsed = still_s >= STILL_HOLD_S
            return self._collapsed
        self._update_centre(grav, fs, t)
        if still_s < STILL_S or self._centre is None or self._centre_s < CENTRE_MIN_S:
            return False
        final = _unit(grav[-max(1, int(0.5 * fs)) :].mean(axis=0))
        off_centre = float(_angle_deg(final, self._centre))
        sudden = orientation_change_deg(grav, fs, still_s)
        min_off = OFF_CENTRE_ACC_DEG if gyro is None else OFF_CENTRE_GYRO_DEG
        self._collapsed = sudden >= COLLAPSE_ANGLE_DEG and off_centre >= min_off
        return self._collapsed
