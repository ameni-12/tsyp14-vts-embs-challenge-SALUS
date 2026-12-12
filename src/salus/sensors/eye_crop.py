"""Eye patches for the trained eye open/closed model, shared by the Kaggle notebook and runtime.

The notebook `notebooks/salus_eye_state.ipynb` embeds this file verbatim
(`scripts/build_eye_notebook.py`), so the model is trained on exactly the patches it sees here.

Runtime: the Haar face box gives two eye boxes by fixed face proportions (no eye detector, so a
closed eye is cropped as reliably as an open one). Training: the MRL Eye Dataset images are
already tight eye crops; the notebook loosens them with random zoom so both look alike.

Each patch is grey, resized to PATCH x PATCH and standardised (zero mean, unit spread), which
removes most of the difference between the dataset's infrared images and a colour webcam.
Frames and patches never leave memory (see camera.py).
"""

import cv2
import numpy as np

PATCH = 32
MIN_SIDE = 12  # a smaller crop carries no usable eye detail
# Eye centres and box size as fractions of the face box (OpenCV frontal-face cascade boxes).
# UNVALIDATED: from typical face proportions, to be checked on the team's webcam recordings.
EYE_CENTRES = ((0.30, 0.38), (0.70, 0.38))
EYE_BOX = 0.28


def eye_boxes(face: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
    """(x, y, w, h) of the image-left and image-right eye inside a face box (x, y, w, h)."""
    fx, fy, fw, fh = face
    side = round(EYE_BOX * fw)
    return [
        (round(fx + cx * fw - side / 2), round(fy + cy * fh - side / 2), side, side)
        for cx, cy in EYE_CENTRES
    ]


def crop(grey: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray | None:
    """The box cut from a grey image, or None if it leaves the image or is too small."""
    x, y, w, h = box
    if w < MIN_SIDE or h < MIN_SIDE or x < 0 or y < 0:
        return None
    if y + h > grey.shape[0] or x + w > grey.shape[1]:
        return None
    return grey[y : y + h, x : x + w]


def prepare(patch: np.ndarray) -> np.ndarray | None:
    """Model input (PATCH, PATCH) float32 from a grey eye patch, or None if it is blank."""
    if patch is None or patch.ndim != 2 or min(patch.shape) < MIN_SIDE:
        return None
    small = cv2.resize(patch.astype(np.float32), (PATCH, PATCH), interpolation=cv2.INTER_AREA)
    spread = float(small.std())
    if spread < 1.0:  # flat patch: lens covered, black frame
        return None
    return ((small - float(small.mean())) / spread).astype(np.float32)
