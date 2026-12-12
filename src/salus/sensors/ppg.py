"""Fingertip pulse from the phone's rear camera (torch on), red channel only.

Safety rule: quality 0 means "no signal", never "emergency". A lifted finger, a dark or a
bright static scene, a saturated sensor, heavy motion or missing data lower `sqi` and keep
`score` at 0.

With only the mean red level we cannot tell a fingertip from a bright static surface. So a
pulse loss is only reported as a *change*: a pulse must first have been tracked with good
quality, and the contact level must stay continuous with that baseline while the pulsatile
part disappears. A finger that was never seen pulsing can never produce PULSE_LOSS.

Every threshold below is UNVALIDATED unless a source is given: they are set on the synthetic
model in `synth.py`, not on recordings of real fingertips.
"""

from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, find_peaks, sosfiltfilt

from salus.protocol.ids import Family
from salus.protocol.interfaces import Evidence, Hint, SampleBatch
from salus.sensors import ppg_features
from salus.sensors.ppg_models import Assessment, PulseModels, default_models
from salus.sensors.window import SampleWindow

SOURCE = "phone_ppg"

# Pulse band. 0.7..3.5 Hz = 42..210 bpm, the band commonly used for camera PPG heart rate
# (e.g. Verkruysse et al. 2008 used 0.75..4 Hz). Rates outside it are not measured.
BAND_HZ = (0.7, 3.5)
MIN_FS_HZ = 10.0  # Nyquist for 3.5 Hz with margin
WINDOW_S = 8.0  # analysis window; ~6 beats at 45 bpm
MIN_WINDOW_S = 5.0  # below this the window is too short to trust
AC_WINDOW_S = 3.0  # recent span used for the pulsatile amplitude (faster loss detection)
STALE_S = 1.0  # newest sample older than this at evaluation time -> no signal
BASELINE_RESET_GAP_S = 5.0  # dropouts longer than this forget the pulse baseline

# Contact. The red level of a fingertip over the lens with the torch on is high (~150..250 on
# 0..255); a cabin scene is usually far darker. UNVALIDATED: depends on phone and exposure.
CONTACT_DC_LOW = 100.0  # contact quality 0 at or below this
CONTACT_DC_HIGH = 140.0  # contact quality 1 at or above this
SATURATED_LEVEL = 254.0  # clipped pixels carry no pulse
SATURATED_FRACTION = 0.2
DC_DRIFT_MAX = 0.03  # slow (<0.5 Hz) variation above 3 % of DC = finger moving. UNVALIDATED

# Motion. Camera PPG pulsatile amplitude is around 0.5..2 % of DC (order of magnitude from the
# smartphone PPG literature); band-limited variation well above that is motion. UNVALIDATED.
MOTION_AC_RATIO = 0.02

# Periodicity / regularity.
PEAK_HALF_WIDTH_HZ = 0.2  # spectral peak (and 2nd harmonic) width counted as "pulse power"
IBI_CV_MAX = 0.25  # beat-to-beat coefficient of variation at which regularity reaches 0
PULSE_PRESENT_Q = 0.55  # periodicity quality above which a pulse is considered tracked
BASELINE_MIN_SQI = 0.6  # only learn the pulse baseline from good windows
BASELINE_ALPHA = 0.2
UNCLEAR_SQI_SCALE = 0.5  # cap on trust for a window that is neither pulse nor quiet contact  # EMA weight for the baseline pulsatile amplitude

# Events.
LOSS_FRACTION = 0.3  # pulsatile amplitude below 30 % of the driver's baseline = gone. UNVALIDATED
DC_JUMP_FRACTION = 0.15  # contact level must stay within 15 % of baseline (same finger)
PULSE_LOSS_HOLD_S = 4.0  # score ramps 0 -> 1 over this. UNVALIDATED
# Plausible band for a seated driver. Upper limit near the age-predicted maximum (220 - age)
# of a middle-aged adult; lower limit just above the measurable band. UNVALIDATED.
HR_LOW_BPM = 40.0
HR_HIGH_BPM = 175.0
# Trained quality model (models/ppg, see ppg_models.py). A window that shows a pulse but that the
# model judges poor keeps only this share of its trust. UNVALIDATED on in-car recordings.
POOR_WINDOW_TRUST = 0.5
RATE_HOLD_S = 8.0  # rate must stay outside the band this long ("several seconds")


@dataclass(frozen=True)
class PpgFeatures:
    dc: float
    ac: float  # std of the band-passed signal over the recent span
    contact_q: float
    motion_q: float
    periodicity_q: float
    saturated: bool
    hr_bpm: float | None


def _ramp(x: float, lo: float, hi: float) -> float:
    return float(np.clip((x - lo) / (hi - lo), 0.0, 1.0))


def _spectral_peak(x: np.ndarray, fs: float) -> tuple[float, float]:
    """Dominant frequency in the pulse band and the fraction of band power around it."""
    n = len(x)
    nfft = max(8192, 1 << int(np.ceil(np.log2(n))))
    spec = np.abs(np.fft.rfft(x * np.hanning(n), nfft)) ** 2
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    band = (freqs >= BAND_HZ[0]) & (freqs <= BAND_HZ[1])
    total = float(spec[band].sum())
    if total <= 0.0 or not np.isfinite(total):
        return 0.0, 0.0
    idx = np.flatnonzero(band)
    k = int(idx[np.argmax(spec[band])])
    if 0 < k < len(spec) - 1:  # parabolic interpolation of the peak
        a, b, c = np.log(spec[k - 1 : k + 2] + 1e-30)
        denom = a - 2 * b + c
        offset = 0.5 * (a - c) / denom if denom != 0 else 0.0
    else:
        offset = 0.0
    f0 = float(freqs[k] + np.clip(offset, -0.5, 0.5) * (freqs[1] - freqs[0]))
    near = (np.abs(freqs - f0) <= PEAK_HALF_WIDTH_HZ) | (
        np.abs(freqs - 2 * f0) <= PEAK_HALF_WIDTH_HZ
    )
    return f0, float(spec[band & near].sum() / total)


def _beat_regularity(bp: np.ndarray, fs: float) -> tuple[float, float | None]:
    """Detect systolic beats (red minima) and score inter-beat regularity."""
    std = float(bp.std())
    if std <= 0.0:
        return 0.0, None
    peaks, _ = find_peaks(-bp, distance=max(1, int(fs * 60.0 / 220.0)), prominence=0.5 * std)
    if len(peaks) < 3:
        return 0.0, None
    ibi = np.diff(peaks) / fs
    cv = float(ibi.std() / ibi.mean())
    bpm = 60.0 * (len(peaks) - 1) / ((peaks[-1] - peaks[0]) / fs)
    return 1.0 - _ramp(cv, 0.0, IBI_CV_MAX), bpm


def analyse_window(red: np.ndarray, fs: float) -> PpgFeatures:
    """Features of one window of mean red levels (0..255). Pure function."""
    x = np.clip(np.asarray(red, dtype=float), 0.0, 255.0)
    dc = float(x.mean())
    saturated = float(np.mean(x >= SATURATED_LEVEL)) > SATURATED_FRACTION
    contact_q = _ramp(dc, CONTACT_DC_LOW, CONTACT_DC_HIGH)
    nothing = PpgFeatures(dc, 0.0, contact_q, 0.0, 0.0, saturated, None)
    if fs < MIN_FS_HZ or len(x) < MIN_WINDOW_S * fs or dc <= 1.0:
        return nothing
    sos_bp = butter(2, BAND_HZ, btype="band", fs=fs, output="sos")
    sos_lp = butter(2, 0.5, btype="low", fs=fs, output="sos")
    bp = sosfiltfilt(sos_bp, x - dc)
    slow = sosfiltfilt(sos_lp, x - dc)
    recent = bp[-int(AC_WINDOW_S * fs) :]
    ac = float(recent.std())
    drift = float(slow.std()) / dc
    ac_ratio = float(bp.std()) / dc
    motion_q = (1.0 - _ramp(ac_ratio, 0.5 * MOTION_AC_RATIO, MOTION_AC_RATIO)) * (
        1.0 - _ramp(drift, 0.5 * DC_DRIFT_MAX, DC_DRIFT_MAX)
    )
    f0, dominance = _spectral_peak(bp, fs)
    regularity, beat_bpm = _beat_regularity(bp, fs)
    agree = beat_bpm is not None and abs(beat_bpm - 60.0 * f0) <= 8.0
    periodicity_q = float(np.sqrt(dominance * regularity)) if agree else 0.0
    hr = 60.0 * f0 if periodicity_q >= PULSE_PRESENT_Q else None
    return PpgFeatures(dc, ac, contact_q, motion_q, periodicity_q, saturated, hr)


class PpgProcessor:
    """Streaming fingertip pulse analysis: push `ppg` batches, evaluate about twice a second."""

    def __init__(self, source: str = SOURCE, models: PulseModels | None = None) -> None:
        self.source = source
        self._win = SampleWindow("ppg", ("red",), WINDOW_S)
        self._models = models if models is not None else default_models()
        self._long = SampleWindow("ppg", ("red",), ppg_features.WINDOW_S)  # the models' window
        self.last_assessment: Assessment | None = None
        self._baseline_ac: float | None = None
        self._baseline_dc: float | None = None
        self._loss_since: float | None = None
        self._rate_since: float | None = None
        self.last_hr_bpm: float | None = None

    def push(self, batch: SampleBatch) -> None:
        restarts = self._win.restarts
        self._long.push(batch)
        if self._win.push(batch) and self._win.restarts != restarts:
            if self._win.last_gap_s > BASELINE_RESET_GAP_S:
                self._forget_baseline()
            self._loss_since = self._rate_since = None

    def _forget_baseline(self) -> None:
        self._baseline_ac = self._baseline_dc = None

    def _no_signal(self, now: float) -> Evidence:
        self._loss_since = self._rate_since = None
        self.last_hr_bpm = None
        self.last_assessment = None
        return Evidence(Family.CARDIAC, self.source, now, 0.0, 0.0)

    def evaluate(self, now: float) -> Evidence:
        if not self._win.fresh(now, STALE_S) or self._win.end_t is None:
            return self._no_signal(now)
        f = analyse_window(self._win.data["red"], self._win.fs)
        t = self._win.end_t
        if f.saturated or f.contact_q <= 0.0:
            if f.contact_q <= 0.0:
                self._forget_baseline()  # contact broken: the next pulse starts afresh
            return self._no_signal(now)
        trust = f.contact_q * f.motion_q
        pulse = f.periodicity_q >= PULSE_PRESENT_Q
        self.last_hr_bpm = f.hr_bpm
        if pulse:
            sqi = trust * f.periodicity_q
            self.last_assessment = self._assess()
            if self.last_assessment is not None and not self.last_assessment.good:
                sqi *= POOR_WINDOW_TRUST  # only ever lowers trust, and never on the loss path
            self._loss_since = None
            if sqi >= BASELINE_MIN_SQI:
                self._learn_baseline(f)
            return self._rate_evidence(now, t, f, sqi)
        self._rate_since = None
        if self._is_quiet_contact(f):
            if self._loss_since is None:
                self._loss_since = t
            score = _ramp(t - self._loss_since, 0.0, PULSE_LOSS_HOLD_S)
            hint = Hint.PULSE_LOSS if score > 0.0 else Hint.NONE
            return Evidence(Family.CARDIAC, self.source, now, score, 0.9 * trust, hint)
        self._loss_since = None
        # Neither a tracked pulse nor a quiet contact: an unusable reading, trusted at most a
        # little (UNCLEAR_SQI_SCALE) so the fusion cannot mistake it for a confident one.
        return Evidence(
            Family.CARDIAC, self.source, now, 0.0, UNCLEAR_SQI_SCALE * trust * f.periodicity_q
        )

    def _assess(self) -> Assessment | None:
        if not self._models.available or self._long.duration_s < 0.8 * ppg_features.WINDOW_S:
            return None
        return self._models.assess(self._long.data["red"], self._long.fs)

    def _learn_baseline(self, f: PpgFeatures) -> None:
        if self._baseline_ac is None or self._baseline_dc is None:
            self._baseline_ac, self._baseline_dc = f.ac, f.dc
            return
        if not 0.5 * self._baseline_ac <= f.ac <= 2.0 * self._baseline_ac:
            return  # a fading or surging pulse must not drag the baseline with it
        a = BASELINE_ALPHA
        self._baseline_ac = (1 - a) * self._baseline_ac + a * f.ac
        self._baseline_dc = (1 - a) * self._baseline_dc + a * f.dc

    def _is_quiet_contact(self, f: PpgFeatures) -> bool:
        if self._baseline_ac is None or self._baseline_dc is None:
            return False
        same_contact = abs(f.dc - self._baseline_dc) <= DC_JUMP_FRACTION * self._baseline_dc
        steady = f.contact_q >= 0.8 and f.motion_q >= 0.8
        return same_contact and steady and f.ac < LOSS_FRACTION * self._baseline_ac

    def _rate_evidence(self, now: float, t: float, f: PpgFeatures, sqi: float) -> Evidence:
        hr = f.hr_bpm
        if hr is None or HR_LOW_BPM <= hr <= HR_HIGH_BPM:
            self._rate_since = None
            return Evidence(Family.CARDIAC, self.source, now, 0.0, sqi)
        if self._rate_since is None:
            self._rate_since = t
        score = _ramp(t - self._rate_since, 0.0, RATE_HOLD_S)
        hint = Hint.PULSE_LOSS if score > 0.0 else Hint.NONE
        return Evidence(Family.CARDIAC, self.source, now, score, sqi, hint)
