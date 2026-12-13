"""The two pulse models trained on Kaggle (notebooks/salus_ppg_quality_rhythm.ipynb).

  quality  BUT PPG, P(window good enough for heart-rate estimation). Held-out people: AUC 0.82
           [0.74, 0.89]; at its threshold 93 % of poor windows are rejected, 54 % of good pass.
  rhythm   MIMIC PERform AF, P(irregular rhythm, atrial fibrillation). Leave-one-patient-out:
           window AUC 0.99 [0.98, 0.99]. ICU patients, labels per patient, not drivers.

How SALUS uses them (models/ppg/model_card.json has every number):
  - quality only LOWERS trust in a window that already shows a pulse. It is never applied to a
    quiet contact, so it can never hide a pulse loss.
  - rhythm is exposed as `PpgProcessor.last_assessment` for the dashboard and the report's cause
    hint (not wired into either yet), never as a score: an irregular rhythm alone is not
    incapacitation and cannot move the car.

A model whose feature fingerprint does not match the feature code in this repository is
refused, so a retrained notebook and stale features can never be mixed silently.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from salus.sensors import ppg_features as pf

log = logging.getLogger(__name__)

MODEL_DIR = Path(__file__).resolve().parents[3] / "models" / "ppg"
QUALITY_FILE = "ppg_quality_lr.json"
RHYTHM_FILE = "ppg_rhythm_lr.json"
_REQUIRED = ("features", "mean", "scale", "coef", "intercept", "threshold", "features_sha256")


def features_fingerprint() -> str:
    return hashlib.sha256(Path(pf.__file__).read_bytes()).hexdigest()


def load(path: Path) -> dict | None:
    """A validated model, or None (missing, malformed or trained on other feature code)."""
    try:
        model = json.loads(path.read_text())
    except (OSError, ValueError):
        log.warning("pulse model %s not loaded", path.name)
        return None
    n = len(pf.FEATURE_NAMES)
    if (
        not isinstance(model, dict)
        or any(k not in model for k in _REQUIRED)
        or list(model["features"]) != list(pf.FEATURE_NAMES)
        or any(len(model[k]) != n for k in ("mean", "scale", "coef"))
        or not all(np.isfinite(model[k]).all() for k in ("mean", "scale", "coef"))
        or not 0.0 < float(model["threshold"]) < 1.0
    ):
        log.warning("pulse model %s is malformed; ignored", path.name)
        return None
    if model["features_sha256"] != features_fingerprint():
        log.warning("pulse model %s was trained on other feature code; ignored", path.name)
        return None
    return model


@dataclass(frozen=True)
class Assessment:
    p_good: float
    good: bool
    p_irregular: float | None  # None when the window is not good enough to judge rhythm


class PulseModels:
    def __init__(self, quality: dict | None, rhythm: dict | None) -> None:
        self.quality = quality
        self.rhythm = rhythm

    @classmethod
    def from_dir(cls, directory: Path = MODEL_DIR) -> "PulseModels":
        return cls(load(directory / QUALITY_FILE), load(directory / RHYTHM_FILE))

    @property
    def available(self) -> bool:
        return self.quality is not None

    def assess(self, absorbance: np.ndarray, fs: float) -> Assessment | None:
        """Judge one 10 s window of a raw absorbance signal (falls at systole)."""
        if self.quality is None:
            return None
        # Remove the baseline first: resampling (any rate but 30 Hz) pads the edges with zeros,
        # and a signal sitting at ~190 would get a huge step there that reads as an arrhythmia.
        # Every feature ignores offset, so at 30 Hz this changes nothing. (Done here, not in
        # ppg_features.py, whose fingerprint the trained models check.)
        x = np.asarray(absorbance, dtype=float)
        feats = pf.extract(pf.pulse_up(x - x.mean()), fs)
        if feats is None:
            return None
        p_good = pf.predict_proba(self.quality, feats)
        good = p_good >= float(self.quality["threshold"])
        p_irr = pf.predict_proba(self.rhythm, feats) if good and self.rhythm else None
        return Assessment(p_good, good, p_irr)


@lru_cache(maxsize=1)
def default_models() -> PulseModels:
    """The repository's models, loaded once per process."""
    return PulseModels.from_dir()
