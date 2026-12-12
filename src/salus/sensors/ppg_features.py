"""Pulse-wave features shared by the Kaggle training notebook and the runtime.

One fixed list of features computed on one 10 s window resampled to 30 Hz, so the phone camera
(30 frames/s), the MAX30102 board and the public datasets all reach the models the same way.
The notebook `notebooks/salus_ppg_quality_rhythm.ipynb` embeds this file verbatim
(`scripts/build_ppg_notebook.py`), so training and runtime cannot drift apart.

Input orientation: "pulse up", i.e. the systolic peak is a maximum. Raw absorbance signals
(phone red channel, MAX30102 counts) fall at systole: pass them through `pulse_up()` first.
Every feature is independent of the signal's scale and offset.

Pure numpy/scipy, no state. A window that cannot be analysed returns `None`, never a guess.
"""

from fractions import Fraction

import numpy as np
from scipy.signal import butter, find_peaks, resample_poly, sosfiltfilt

TARGET_FS = 30.0
WINDOW_S = 10.0
PULSE_BAND_HZ = (0.7, 3.5)  # 42..210 bpm, same band as ppg.py
SPECTRUM_HZ = (0.5, 8.0)
NOISE_BAND_HZ = (4.0, 12.0)
HARMONIC_HALF_WIDTH_HZ = 0.2
MIN_BEATS = 3

FEATURE_NAMES = (
    "hr_spectral_bpm",
    "spectral_dominance",
    "spectral_entropy",
    "hr_beats_bpm",
    "hr_disagreement_bpm",
    "ibi_cv",
    "ibi_rmssd_norm",
    "ibi_big_jump_fraction",
    "ibi_range_norm",
    "template_correlation",
    "amplitude_cv",
    "skewness",
    "kurtosis",
    "drift_ratio",
    "noise_ratio",
    "zero_crossings_per_s",
    "enough_beats",
)


def pulse_up(raw: np.ndarray) -> np.ndarray:
    """Turn an absorbance-like signal (falls at systole) into a pulse-up signal."""
    return -np.asarray(raw, dtype=float)


def resample_to_target(x: np.ndarray, fs: float) -> np.ndarray:
    """Resample to TARGET_FS with a polyphase filter (anti-aliased)."""
    x = np.asarray(x, dtype=float)
    if abs(fs - TARGET_FS) < 1e-9:
        return x
    ratio = Fraction(TARGET_FS / fs).limit_denominator(200)
    return resample_poly(x, ratio.numerator, ratio.denominator)


def _band_power(freqs, spec, lo, hi):
    sel = (freqs >= lo) & (freqs <= hi)
    return float(spec[sel].sum())


def _ibi_features(bp: np.ndarray, fs: float):
    std = float(bp.std())
    peaks, props = find_peaks(bp, distance=max(1, int(fs * 60.0 / 220.0)), prominence=0.5 * std)
    if len(peaks) < MIN_BEATS:
        return peaks, None
    ibi = np.diff(peaks) / fs
    mean = float(ibi.mean())
    jumps = np.abs(np.diff(ibi)) if len(ibi) > 1 else np.zeros(1)
    feats = (
        60.0 / mean,
        float(ibi.std() / mean),
        float(np.sqrt(np.mean(jumps**2)) / mean),
        float(np.mean(jumps > 0.15 * mean)),
        float((ibi.max() - ibi.min()) / mean),
        float(props["prominences"].std() / (props["prominences"].mean() + 1e-12)),
    )
    return peaks, feats


def _template_correlation(bp: np.ndarray, peaks: np.ndarray, fs: float) -> float:
    half = int(0.3 * fs)
    beats = [bp[p - half : p + half] for p in peaks if p - half >= 0 and p + half <= len(bp)]
    if len(beats) < MIN_BEATS:
        return 0.0
    beats = np.array(beats)
    template = np.median(beats, axis=0)
    corr = [np.corrcoef(b, template)[0, 1] for b in beats]
    return float(np.nan_to_num(np.mean(corr)))


def extract(x: np.ndarray, fs: float) -> np.ndarray | None:
    """Feature vector (order: FEATURE_NAMES) of one pulse-up window, or None if unusable."""
    x = resample_to_target(np.asarray(x, dtype=float), fs)
    fs = TARGET_FS
    if len(x) < int(0.8 * WINDOW_S * fs) or not np.all(np.isfinite(x)):
        return None
    x = x - x.mean()
    if float(x.std()) <= 1e-12:
        return None
    bp = sosfiltfilt(butter(2, PULSE_BAND_HZ, btype="band", fs=fs, output="sos"), x)
    slow = sosfiltfilt(butter(2, 0.5, btype="low", fs=fs, output="sos"), x)
    if float(bp.std()) <= 1e-12:
        return None

    n = len(x)
    nfft = max(4096, 1 << int(np.ceil(np.log2(n))))
    spec = np.abs(np.fft.rfft(x * np.hanning(n), nfft)) ** 2
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)
    band = (freqs >= PULSE_BAND_HZ[0]) & (freqs <= PULSE_BAND_HZ[1])
    f0 = float(freqs[np.flatnonzero(band)[np.argmax(spec[band])]])
    wide = (freqs >= SPECTRUM_HZ[0]) & (freqs <= SPECTRUM_HZ[1])
    near = (np.abs(freqs - f0) <= HARMONIC_HALF_WIDTH_HZ) | (
        np.abs(freqs - 2 * f0) <= HARMONIC_HALF_WIDTH_HZ
    )
    wide_total = float(spec[wide].sum()) + 1e-30
    dominance = float(spec[wide & near].sum()) / wide_total
    p = spec[wide] / wide_total
    entropy = float(-np.sum(p * np.log(p + 1e-30)) / np.log(len(p)))
    noise = _band_power(freqs, spec, *NOISE_BAND_HZ) / (
        _band_power(freqs, spec, *PULSE_BAND_HZ) + 1e-30
    )

    peaks, ibi = _ibi_features(bp, fs)
    if ibi is None:
        beats_bpm, cv, rmssd, big, rng, amp_cv, enough = 0.0, 1.0, 1.0, 1.0, 2.0, 1.0, 0.0
    else:
        beats_bpm, cv, rmssd, big, rng, amp_cv = ibi
        enough = 1.0
    z = (bp - bp.mean()) / bp.std()
    feats = [
        60.0 * f0,
        dominance,
        entropy,
        beats_bpm,
        abs(beats_bpm - 60.0 * f0) if enough else 200.0,
        cv,
        rmssd,
        big,
        rng,
        _template_correlation(bp, peaks, fs) if enough else 0.0,
        amp_cv,
        float(np.mean(z**3)),
        float(np.mean(z**4)),
        float(slow.std() / bp.std()),
        float(noise),
        float(np.sum(np.diff(np.signbit(bp)) != 0) / (n / fs)),
        enough,
    ]
    return np.asarray(feats, dtype=float)


def windows(x: np.ndarray, fs: float, step_s: float = WINDOW_S):
    """Consecutive WINDOW_S windows of a long recording (non-overlapping by default)."""
    size, step = int(WINDOW_S * fs), int(step_s * fs)
    for start in range(0, len(x) - size + 1, step):
        yield start / fs, x[start : start + size]


def predict_proba(model: dict, feats: np.ndarray) -> float:
    """Probability from an exported logistic-regression model (the notebook's JSON)."""
    if list(model["features"]) != list(FEATURE_NAMES):
        raise ValueError("model was trained on a different feature list")
    z = (feats - np.asarray(model["mean"])) / np.asarray(model["scale"])
    logit = float(np.dot(np.asarray(model["coef"]), z) + model["intercept"])
    return float(1.0 / (1.0 + np.exp(-np.clip(logit, -50, 50))))
