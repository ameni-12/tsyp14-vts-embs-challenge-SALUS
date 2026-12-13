"""The seat-belt sensor: breathing from the strain of the belt across the chest.

A strain gauge in the belt stretches with every breath. The monitor finds breaths as peaks in
the last 30 s and calls the breathing stopped after 10 s without a breath (the usual definition of
apnea), or when the last 12 s are nearly flat. Like the ECG,
this is a reading for the dashboard and the emergency report: it never feeds the fusion, so it
can neither cause nor prevent a stop.

SALUS has no belt hardware: `strain` is a synthetic signal for the demo (a sine at the breathing
rate with breath-to-breath variation and sensor noise). It is a model, not a recording, and the
thresholds below are UNVALIDATED on a real belt.
"""

import numpy as np
from scipy.signal import butter, find_peaks, sosfiltfilt

FS = 25.0
RATE_WINDOW_S = 30.0
APNEA_WINDOW_S = 12.0
MIN_DATA_S = 15.0
APNEA_STD = 0.08  # belt strain (normalised units) below this for APNEA_WINDOW_S: no breathing. UNVALIDATED
MAX_RATE_BPM = 60.0
APNEA_S = 10.0  # no breath for this long: breathing has stopped (common clinical definition of apnea)
BREATH_BAND_HZ = 1.0  # breathing is slower than 60 /min: faster wiggles are jerks and noise
BREATH_PROMINENCE = 0.3  # a breath rises at least this far (1.0 = a normal breath). UNVALIDATED


def strain(duration_s: float, *, rate_bpm: float = 14.0, stop_at_s: float | None = None,
           fast_from_s: float | None = None, fast_rate_bpm: float = 28.0, fs: float = FS,
           seed: int = 0) -> np.ndarray:
    """Belt strain in normalised units (1.0 = a normal breath). Deterministic for a seed."""
    if not (0 < rate_bpm <= MAX_RATE_BPM and 0 < fast_rate_bpm <= MAX_RATE_BPM):
        raise ValueError("breathing rates must be 0..60 per minute")
    if not duration_s > 0:
        raise ValueError("duration must be positive")
    rng = np.random.default_rng(seed)
    n = int(duration_s * fs)
    t = np.arange(n) / fs
    rate = np.full(n, rate_bpm / 60.0)
    amp = np.ones(n)
    if fast_from_s is not None:
        fast = t >= fast_from_s
        rate[fast] = fast_rate_bpm / 60.0
        amp[fast] = 0.7  # shallow, fast breaths
    rate *= 1.0 + 0.05 * np.convolve(rng.normal(size=n), np.ones(50) / 50, mode="same")
    if stop_at_s is not None:
        amp *= np.clip(1.0 - (t - stop_at_s) / 4.0, 0.0, 1.0)  # a few weaker breaths, then none
    x = amp * np.sin(2 * np.pi * np.cumsum(rate) / fs)
    if fast_from_s is not None:
        x += np.where(t >= fast_from_s, 0.25 * rng.normal(size=n), 0.0)  # jerks of the seizure
    return x + 0.02 * rng.normal(size=n)


class BreathingMonitor:
    """Rolling breathing rate from belt strain on the DMS clock."""

    def __init__(self, fs: float = FS) -> None:
        self.fs = fs
        self._t0: float | None = None
        self._x = np.zeros(0)

    def push(self, samples: np.ndarray, t0: float) -> None:
        """A block of strain samples whose first sample is at DMS time t0 (replaces any before)."""
        self._x, self._t0 = np.asarray(samples, dtype=float), t0

    def rate(self, now: float) -> float | None:
        """Breaths per minute; 0.0 when breathing has stopped; None with too little data."""
        if self._t0 is None:
            return None
        end = int((now - self._t0) * self.fs)
        if end < MIN_DATA_S * self.fs or end > len(self._x):
            return None
        recent = self._x[end - int(APNEA_WINDOW_S * self.fs):end]
        if np.std(recent) < APNEA_STD:
            return 0.0
        window = self._x[max(0, end - int(RATE_WINDOW_S * self.fs)):end]
        window = sosfiltfilt(butter(2, BREATH_BAND_HZ, btype="low", fs=self.fs, output="sos"),
                             window - np.mean(window))
        peaks, _ = find_peaks(window, distance=int(self.fs * 60.0 / MAX_RATE_BPM),
                              prominence=max(BREATH_PROMINENCE, 0.5 * np.std(window)))
        since_breath = (len(window) - (peaks[-1] if len(peaks) else 0)) / self.fs
        if since_breath >= APNEA_S:
            return 0.0
        if len(peaks) < 3:
            return None
        return 60.0 * (len(peaks) - 1) * self.fs / (peaks[-1] - peaks[0])
