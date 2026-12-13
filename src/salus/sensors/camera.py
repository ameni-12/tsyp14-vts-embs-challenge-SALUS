"""Driver-facing webcam through OpenCV.

Privacy: frames stay in memory, inside this module, for the time of one analysis. They are
never written to disk or logged; only FaceObservation features leave. One exception, only in
demo mode and only when asked for: a `preview` callback (the demo console, salus.console) gets
each frame to draw the analysis on it and show it on the laptop's own screen (127.0.0.1).

Two analysers:
  HaarAnalyser        OpenCV's bundled Haar cascades (no download). Face presence, the face
                      position and eye state: the trained eye model (models/eye, see
                      eye_model.py) when present, else a crude proxy (no eyes found in a face).
  LandmarkerAnalyser  MediaPipe Face Landmarker (Tasks API, VIDEO mode). Needs the model file
                      `face_landmarker.task`, which is not bundled and not downloaded here.
"""

import logging
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np

from salus.protocol.interfaces import Evidence
from salus.sensors.eye_model import EyeModel
from salus.sensors.face import FaceObservation, FaceTracker, ear_from_mesh, head_pitch_deg

log = logging.getLogger(__name__)

CAMERA_INDICES = (0, 1, 2, 3)
FRAME_WIDTH = 640
FRAME_HEIGHT = 480
ANALYSIS_WIDTH = 320  # Haar runs on a downscaled grey frame
MIN_FACE_FRACTION = 0.15  # smallest face width as a fraction of the analysis frame
EYE_REGION = 0.6  # eyes are searched in the upper 60 % of the face box
FACE_CASCADE = "haarcascade_frontalface_default.xml"
# On this laptop's webcam the plain eye cascade on the full-resolution face found eyes in
# 57/57 face frames; the eyeglasses variant on a 320 px frame found almost none.
EYE_CASCADE = "haarcascade_eye.xml"
NOMINAL_FPS = 30.0
# Eye proxy: "no eye found" only means "closed" for a driver whose eyes the cascade found
# reliably in the recent past (5..30 s ago). Otherwise eye state is unknown. UNVALIDATED.
EYE_RECENT_S = 5.0
EYE_REFERENCE_S = 30.0
EYE_FOUND_MIN = 0.5


class Capture(Protocol):
    def read(self) -> tuple[bool, np.ndarray | None]: ...

    def release(self) -> None: ...


class Analyser(Protocol):
    def __call__(self, frame: np.ndarray, t: float) -> FaceObservation: ...

    def close(self) -> None: ...


Box = tuple[int, int, int, int]  # x, y, width, height in frame pixels
# preview(frame, observation, evidence, face box or None): must not keep the frame
Preview = Callable[[np.ndarray, FaceObservation, Evidence, "Box | None"], None]


def _grey(frame: np.ndarray) -> np.ndarray:
    if not isinstance(frame, np.ndarray) or frame.ndim not in (2, 3) or frame.size == 0:
        raise ValueError("expected an image array")
    img = frame if frame.dtype == np.uint8 else np.clip(frame, 0, 255).astype(np.uint8)
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def _load_cascade(name: str) -> cv2.CascadeClassifier:
    path = str(Path(cv2.data.haarcascades) / name)
    cascade = cv2.CascadeClassifier(path)
    if cascade.empty():
        raise RuntimeError(f"cannot load OpenCV cascade {name}")
    return cascade


class EyeProxy:
    """Turns per-frame "eyes found" into open / closed / unknown (None)."""

    def __init__(self, fps: float = NOMINAL_FPS) -> None:
        self._recent = max(1, int(EYE_RECENT_S * fps))
        self._found: deque[bool] = deque(maxlen=int(EYE_REFERENCE_S * fps) + self._recent)

    def update(self, found: bool) -> bool | None:
        self._found.append(bool(found))
        reference = list(self._found)[: -self._recent]
        if len(reference) < self._recent or sum(reference) < EYE_FOUND_MIN * len(reference):
            return None
        return not found


class HaarAnalyser:
    """Fallback analyser using cascades shipped with OpenCV."""

    def __init__(self, eye_model: EyeModel | None = None, use_eye_model: bool = True) -> None:
        self._face = _load_cascade(FACE_CASCADE)
        self._eyes = _load_cascade(EYE_CASCADE)
        self._proxy = EyeProxy()
        self._eye_model = eye_model or (EyeModel.load() if use_eye_model else None)
        self.last_box: Box | None = None  # the face found in the latest frame (for a preview)

    def __call__(self, frame: np.ndarray, t: float) -> FaceObservation:
        grey = _grey(frame)
        brightness = float(grey.mean())
        scale = ANALYSIS_WIDTH / grey.shape[1] if grey.shape[1] > ANALYSIS_WIDTH else 1.0
        small = cv2.resize(grey, None, fx=scale, fy=scale) if scale < 1.0 else grey
        small = cv2.equalizeHist(small)
        min_side = max(20, int(MIN_FACE_FRACTION * small.shape[1]))
        faces = self._face.detectMultiScale(small, 1.1, 5, minSize=(min_side, min_side))
        self.last_box = None
        if len(faces) == 0:
            return FaceObservation(face=False, brightness=brightness)
        x, y, w, h = (int(v / scale) for v in max(faces, key=lambda f: f[2] * f[3]))
        self.last_box = (x, y, w, h)
        return FaceObservation(
            face=True,
            brightness=brightness,
            eyes_closed=self._eyes_closed(grey, (x, y, w, h)),
            face_cy=(y + h / 2.0) / h,
        )

    def _eyes_closed(self, grey: np.ndarray, face: tuple[int, int, int, int]) -> bool | None:
        if self._eye_model is not None:
            closed = self._eye_model.eyes_closed(grey, face)
            if closed is not None:
                return closed
        x, y, w, h = face
        roi = cv2.equalizeHist(grey[y : y + int(EYE_REGION * h), x : x + w])
        side = max(8, w // 8)
        eyes = self._eyes.detectMultiScale(roi, 1.1, 3, minSize=(side, side))
        return self._proxy.update(len(eyes) > 0)

    def close(self) -> None:
        pass


class LandmarkerAnalyser:
    """MediaPipe Face Landmarker, Tasks API, VIDEO running mode (one face)."""

    def __init__(self, model_path: str | Path) -> None:
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f"face landmarker model not found: {path}")
        from mediapipe.tasks.python import vision
        from mediapipe.tasks.python.core.base_options import BaseOptions

        options = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(path)),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(options)
        self._last_ms = -1
        self.last_box: Box | None = None

    def __call__(self, frame: np.ndarray, t: float) -> FaceObservation:
        import mediapipe as mp

        if not isinstance(frame, np.ndarray) or frame.ndim != 3:
            raise ValueError("expected a BGR image")
        brightness = float(_grey(frame).mean())
        rgb = np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        stamp = max(int(t * 1000.0), self._last_ms + 1)  # VIDEO mode needs increasing stamps
        self._last_ms = stamp
        result = self._landmarker.detect_for_video(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), stamp
        )
        self.last_box = None
        if not result.face_landmarks:
            return FaceObservation(face=False, brightness=brightness)
        h, w = frame.shape[:2]
        # Normalised x, y; z uses the same scale as x. Convert to pixels so EAR is not skewed.
        lm = np.array([(p.x * w, p.y * h, p.z * w) for p in result.face_landmarks[0]])
        lo, hi = lm[:, :2].min(axis=0), lm[:, :2].max(axis=0)
        self.last_box = (int(lo[0]), int(lo[1]), int(hi[0] - lo[0]), int(hi[1] - lo[1]))
        return FaceObservation(
            face=True,
            brightness=brightness,
            ear=ear_from_mesh(lm),
            pitch_deg=head_pitch_deg(lm),
        )

    def close(self) -> None:
        self._landmarker.close()


class WebcamMonitor:
    """CameraMonitor for adapters.WebcamAdapter: one blocking frame read per step."""

    def __init__(self, capture: Capture, analyser: Analyser, tracker: FaceTracker,
                 preview: Preview | None = None) -> None:
        self._cap = capture
        self._analyser = analyser
        self._tracker = tracker
        self.preview = preview  # demo console only (see the module docstring)

    def step(self, now: float) -> Evidence:
        ok, frame = self._cap.read()
        if not ok or frame is None:
            raise RuntimeError("webcam returned no frame")
        try:
            obs = self._analyser(frame, now)
            evidence = self._tracker.update(now, obs)
            if self.preview is not None:
                try:
                    self.preview(frame, obs, evidence, getattr(self._analyser, "last_box", None))
                except Exception:
                    log.exception("camera preview failed")
        except cv2.error as exc:
            raise RuntimeError(f"frame analysis failed: {exc}") from None
        finally:
            del frame  # the frame is not kept beyond this analysis
        return evidence

    def close(self) -> None:
        self._cap.release()
        self._analyser.close()


def open_capture(index: int | None = None) -> tuple[cv2.VideoCapture, int]:
    """Open the first webcam that delivers a frame (or the given index)."""
    for i in (index,) if index is not None else CAMERA_INDICES:
        cap = cv2.VideoCapture(i, cv2.CAP_V4L2)
        if cap.isOpened():
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_WIDTH)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_HEIGHT)
            ok, frame = cap.read()
            del frame
            if ok:
                return cap, i
        cap.release()
    raise RuntimeError("no webcam delivered a frame")


def open_monitor(index: int | None = None, model_path: str | Path | None = None,
                 preview: Preview | None = None) -> WebcamMonitor:
    """Webcam monitor: MediaPipe landmarks if a model file is given, Haar cascades otherwise."""
    analyser: Analyser = LandmarkerAnalyser(model_path) if model_path else HaarAnalyser()
    try:
        cap, i = open_capture(index)
    except RuntimeError:
        analyser.close()
        raise
    log.info("webcam %d opened with %s", i, type(analyser).__name__)
    return WebcamMonitor(cap, analyser, FaceTracker(), preview)
