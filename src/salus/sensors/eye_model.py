"""The eye open/closed CNN trained on Kaggle (notebooks/salus_eye_state.ipynb).

MRL Eye Dataset, 7 people never seen in training: AUC 0.996 [0.986, 1.000], 96 % of closed
and 98 % of open eyes right at the threshold (93 % each with glasses). Infrared lab crops, not
our colour webcam: UNVALIDATED in the car until checked on the team's own recordings.

Runs with OpenCV's own runtime (cv2.dnn, 0.25 ms per eye), so no new package. The model is
refused unless its file hash and the eye-crop code it was trained with match model_card.json.
One frame's answer is only a reading; FaceTracker still needs eyes closed for seconds.
"""

import hashlib
import json
import logging
from pathlib import Path

import cv2
import numpy as np

from salus.sensors import eye_crop

log = logging.getLogger(__name__)

MODEL_DIR = Path(__file__).resolve().parents[3] / "models" / "eye"


class EyeModel:
    def __init__(self, net: cv2.dnn.Net, threshold_open: float) -> None:
        self._net = net
        self.threshold_open = threshold_open

    @classmethod
    def load(cls, directory: Path = MODEL_DIR) -> "EyeModel | None":
        try:
            card = json.loads((directory / "model_card.json").read_text())
            onnx = (directory / "eye_state.onnx").read_bytes()
            threshold = float(card["threshold_open"])
            expected = (card["onnx_sha256"], card["eye_crop_sha256"])
        except (OSError, ValueError, KeyError, TypeError):
            log.info("eye model not loaded; using the cascade eye proxy")
            return None
        actual = (
            hashlib.sha256(onnx).hexdigest(),
            hashlib.sha256(Path(eye_crop.__file__).read_bytes()).hexdigest(),
        )
        if actual != expected or not 0.0 < threshold < 1.0:
            log.warning("eye model does not match its card or the eye-crop code; ignored")
            return None
        try:
            net = cv2.dnn.readNetFromONNX(str(directory / "eye_state.onnx"))
        except cv2.error:
            log.warning("eye model could not be read by OpenCV; ignored")
            return None
        return cls(net, threshold)

    def p_open(self, patch: np.ndarray) -> float | None:
        """Probability the eye in a grey patch is open, or None for an unusable patch."""
        x = eye_crop.prepare(patch)
        if x is None:
            return None
        self._net.setInput(x[None, None])
        logit = float(self._net.forward().reshape(-1)[0])
        return float(1.0 / (1.0 + np.exp(-np.clip(logit, -50.0, 50.0))))

    def eyes_closed(self, grey: np.ndarray, face: tuple[int, int, int, int]) -> bool | None:
        """Closed if every readable eye in the face is closed; None if no eye is readable."""
        probs = [
            self.p_open(patch)
            for box in eye_crop.eye_boxes(face)
            if (patch := eye_crop.crop(grey, box)) is not None
        ]
        probs = [p for p in probs if p is not None]
        if not probs:
            return None
        return all(p < self.threshold_open for p in probs)
