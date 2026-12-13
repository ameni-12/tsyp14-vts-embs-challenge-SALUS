"""Single-lead ECG: a synthetic seat-belt signal for the demo and the trained beat model.

SALUS has no ECG hardware yet: the MAX30102 and the phone give a pulse wave, not an ECG. This
module exists for the bench demo, where simulated seat-belt electrodes stream ECG and the beat
model (models/ecg_rhythm, MIT-BIH, notebooks/salus_ecg_rhythm_t4.ipynb) labels every beat.
Its result is a reading for the dashboard, the assistant and the emergency report only: it
never feeds the fusion, so it can neither cause nor prevent a stop.

Beat model on MIT-BIH test patients (DS2): sensitivity 96 % for ventricular beats (V), 83 %
normal (N), 22 % supraventricular (S), 5 % fusion (F). Read S and F results as unreliable.

The synthetic ECG is a sum of Gaussian waves per beat (P, Q, R, S, T), in the spirit of
McSharry et al. 2003; it is a model, not a recording, and makes no clinical claim.
"""

import hashlib
import json
import logging
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from scipy.signal import butter, sosfiltfilt

from salus.protocol.sealed import EcgRhythm

log = logging.getLogger(__name__)

FS = 360.0  # MIT-BIH sample rate, the model's input rate
BEFORE, AFTER = 90, 166  # window around the R peak, in samples
CLASSES = ("N", "S", "V", "F", "Q")
SUMMARY_S = 30.0  # beats summarised over the last 30 s
HR_WINDOW_S = 10.0
MIN_BEATS_FOR_SHARE = 5
FREQUENT_V_PCT = 10.0  # ventricular share (30 s) reported as frequent ventricular beats
NO_BEAT_S = 5.0  # beats seen before, none for this long: "no beats"
LOCAL_RR_BEATS = 10
MODEL_DIR = Path(__file__).resolve().parents[3] / "models" / "ecg_rhythm"
ONNX_FILE = "salus_ecg_cnn.onnx"

# (centre s from R, amplitude mV, width s) for each wave. Centres of P and T scale with RR.
_NORMAL = (("P", -0.20, 0.15, 0.025), ("Q", -0.035, -0.12, 0.010), ("R", 0.0, 1.10, 0.011),
           ("S", 0.035, -0.28, 0.012), ("T", 0.26, 0.32, 0.055))
_PVC = (("R", 0.0, 1.45, 0.030), ("S", 0.075, -0.55, 0.030), ("T", 0.30, -0.45, 0.070))


@dataclass(frozen=True)
class EcgSegment:
    signal: np.ndarray  # mV at FS
    r_index: np.ndarray  # sample index of each R peak
    kinds: tuple[str, ...]  # "N" or "V" as generated, for tests only


def synthesize(rr_s: list[float], pvc: list[bool], seed: int = 0, noise_mv: float = 0.02,
               lead_in_s: float = 0.6) -> EcgSegment:
    """ECG for the given RR intervals (seconds before each beat); pvc[i] marks ventricular beats."""
    if len(rr_s) != len(pvc) or not rr_s:
        raise ValueError("rr_s and pvc must be non-empty and of equal length")
    if not all(0.25 <= r <= 3.0 for r in rr_s):
        raise ValueError("RR intervals must be 0.25..3 s")
    rng = np.random.default_rng(seed)
    r_times = lead_in_s + np.cumsum(rr_s)
    n = int((r_times[-1] + 1.0) * FS)
    t = np.arange(n) / FS
    x = np.zeros(n)
    for rt, rr, v in zip(r_times, rr_s, pvc, strict=True):
        waves = _PVC if v else _NORMAL
        stretch = float(np.clip(rr / 0.8, 0.7, 1.3)) ** 0.5
        for name, centre, amp, width in waves:
            c = centre * (stretch if name in ("P", "T") else 1.0)
            lo, hi = int((rt + c - 5 * width) * FS), int((rt + c + 5 * width) * FS) + 1
            lo, hi = max(lo, 0), min(hi, n)
            seg = t[lo:hi]
            x[lo:hi] += amp * (1 + 0.04 * rng.normal()) * np.exp(-0.5 * ((seg - rt - c) / width) ** 2)
    x += 0.08 * np.sin(2 * np.pi * 0.25 * t + rng.uniform(0, 2 * np.pi))  # breathing wander
    x += noise_mv * rng.normal(size=n)
    return EcgSegment(x, np.round(r_times * FS).astype(int), tuple("V" if v else "N" for v in pvc))


def bandpass(x: np.ndarray) -> np.ndarray:
    sos = butter(3, [0.5, 40.0], btype="band", fs=FS, output="sos")
    return sosfiltfilt(sos, x)


class BeatModel:
    """The ONNX beat classifier run with OpenCV (inputs "beat" 1x1x256 and "rr" 1x5)."""

    def __init__(self, net: cv2.dnn.Net) -> None:
        self._net = net

    @classmethod
    def load(cls, directory: Path = MODEL_DIR) -> "BeatModel | None":
        try:
            card = json.loads((directory / "model_card.json").read_text())
            expected = card["files_sha256"][ONNX_FILE]
            actual = hashlib.sha256((directory / ONNX_FILE).read_bytes()).hexdigest()
        except (OSError, ValueError, KeyError, TypeError):
            log.info("ECG beat model not loaded")
            return None
        if actual != expected:
            log.warning("ECG beat model does not match its card; ignored")
            return None
        try:
            return cls(cv2.dnn.readNetFromONNX(str(directory / ONNX_FILE)))
        except cv2.error:
            log.warning("ECG beat model could not be read by OpenCV; ignored")
            return None

    def classify(self, window: np.ndarray, rr: np.ndarray) -> str:
        self._net.setInput(window.astype(np.float32).reshape(1, 1, -1), "beat")
        self._net.setInput(rr.astype(np.float32).reshape(1, 5), "rr")
        probs = self._net.forward("probs").reshape(-1)
        return CLASSES[int(np.argmax(probs))]


def classify_segment(model: BeatModel, seg: EcgSegment) -> list[tuple[int, str]]:
    """Label every beat that has a full window and a beat on each side: [(r_index, class)]."""
    x = bandpass(seg.signal)
    r = seg.r_index
    out = []
    for i in range(1, len(r) - 1):
        if r[i] - BEFORE < 0 or r[i] + AFTER > len(x):
            continue
        rr_all = np.diff(r[: i + 1]) / FS
        pre, post = (r[i] - r[i - 1]) / FS, (r[i + 1] - r[i]) / FS
        local = float(np.mean(rr_all[-LOCAL_RR_BEATS:]))
        feats = np.array([pre, post, local, pre / local, post / local])
        out.append((int(r[i]), model.classify(x[r[i] - BEFORE : r[i] + AFTER], feats)))
    return out


@dataclass(frozen=True)
class EcgSummary:
    beats: int
    counts: dict[str, int]
    hr_bpm: float | None
    since_last_beat_s: float | None = None  # None: no beat seen yet

    @property
    def rhythm(self) -> EcgRhythm:
        """The verdict for the emergency report. Never a stop decision (see module doc)."""
        if self.since_last_beat_s is None:
            return EcgRhythm.NOT_MEASURED
        if self.since_last_beat_s > NO_BEAT_S:
            return EcgRhythm.NO_BEATS
        share = self.ventricular_pct
        if share is None:
            return EcgRhythm.NOT_MEASURED
        return EcgRhythm.FREQUENT_VENTRICULAR if share >= FREQUENT_V_PCT else EcgRhythm.NORMAL_BEATS

    @property
    def ventricular_pct(self) -> float | None:
        """Share of ventricular beats; None with too few beats for a share to mean anything."""
        if self.beats < MIN_BEATS_FOR_SHARE:
            return None
        return 100.0 * self.counts.get("V", 0) / self.beats


class EcgMonitor:
    """Rolling 30 s summary of labelled beats on the DMS clock."""

    def __init__(self, model: BeatModel) -> None:
        self._model = model
        self._beats: deque[tuple[float, str]] = deque()
        self._last_beat: float | None = None  # newest beat already summarised (<= now)

    def push(self, seg: EcgSegment, t0: float, since: float | None = None) -> None:
        """Label a segment whose sample 0 is at DMS time t0. With `since`, the segment replaces
        every beat from that time on (the demo retelling its story live)."""
        if since is not None:
            self._beats = deque(b for b in self._beats if b[0] < since)
        for idx, label in classify_segment(self._model, seg):
            t = t0 + idx / FS
            if since is None or t >= since:
                self._beats.append((t, label))

    def summary(self, now: float) -> EcgSummary:
        due = [t for t, _ in self._beats if t <= now]
        if due:  # before old beats are dropped, so a long pause still reads as "no beats"
            self._last_beat = max(due[-1], self._last_beat or due[-1])
        while self._beats and self._beats[0][0] < now - SUMMARY_S:
            self._beats.popleft()
        recent = [b for b in self._beats if b[0] <= now]
        counts = {c: sum(1 for _, lab in recent if lab == c) for c in CLASSES}
        latest = [t for t, _ in recent if t >= now - HR_WINDOW_S]  # rate from the last 10 s only
        span = latest[-1] - latest[0] if len(latest) > 1 else 0.0
        hr = 60.0 * (len(latest) - 1) / span if span > 0 else None
        age = None if self._last_beat is None else now - self._last_beat
        return EcgSummary(len(recent), counts, hr, age)
