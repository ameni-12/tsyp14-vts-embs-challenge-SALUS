"""Webcam preview for the demo console: the analyser's view of the latest frame, as JPEG.

The camera worker thread calls `offer` with every analysed frame. At most PREVIEW_FPS frames a
second are drawn on (face box, eye state, head drop, camera evidence) and JPEG-encoded; the
frame itself is not kept. Only the latest JPEG is held, in memory, for the console's MJPEG
stream on 127.0.0.1. Nothing is written to disk.
"""

import threading
import time
from collections.abc import Callable

import cv2
import numpy as np

from salus.protocol.interfaces import Evidence, Hint
from salus.sensors.face import FaceObservation

PREVIEW_FPS = 10.0
PREVIEW_WIDTH = 640
JPEG_QUALITY = 70
OK_BGR = (94, 160, 34)  # green
WARN_BGR = (11, 158, 245)  # amber
ALARM_BGR = (68, 68, 239)  # red


def _eyes(obs: FaceObservation) -> str:
    closed = obs.eyes_closed
    if closed is None and obs.ear is not None:
        closed = obs.ear < 0.2
    return "unknown" if closed is None else ("closed" if closed else "open")


class CameraPreview:
    def __init__(self, fps: float = PREVIEW_FPS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if not fps > 0:
            raise ValueError("fps must be positive")
        self._period = 1.0 / fps
        self._clock = clock
        self._lock = threading.Lock()
        self._next = 0.0
        self._jpeg: bytes | None = None
        self._seq = 0
        self._summary: dict | None = None

    def offer(self, frame: np.ndarray, obs: FaceObservation, evidence: Evidence,
              box: tuple[int, int, int, int] | None) -> None:
        now = self._clock()
        if now < self._next:
            return
        self._next = now + self._period
        summary = {
            "face": obs.face,
            "eyes": _eyes(obs) if obs.face else "no face",
            "head_drop": evidence.hint is Hint.COLLAPSE,
            "score": round(evidence.score, 2),
            "quality": round(evidence.sqi, 2),
            "hint": evidence.hint.value,
        }
        jpeg = self._draw(frame, summary, box)
        with self._lock:
            self._jpeg, self._summary = jpeg, summary
            self._seq += 1

    def latest(self) -> tuple[int, bytes | None]:
        with self._lock:
            return self._seq, self._jpeg

    @property
    def summary(self) -> dict | None:
        with self._lock:
            return None if self._summary is None else dict(self._summary)

    @staticmethod
    def _draw(frame: np.ndarray, summary: dict, box) -> bytes:
        img = frame if frame.ndim == 3 else cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        scale = PREVIEW_WIDTH / img.shape[1] if img.shape[1] > PREVIEW_WIDTH else 1.0
        img = cv2.resize(img, None, fx=scale, fy=scale) if scale < 1.0 else img.copy()
        alarm = summary["head_drop"] or summary["score"] >= 0.5
        colour = ALARM_BGR if alarm else (WARN_BGR if summary["eyes"] == "closed" else OK_BGR)
        if box is not None:
            x, y, w, h = (int(v * scale) for v in box)
            cv2.rectangle(img, (x, y), (x + w, y + h), colour, 3)
        lines = [f"eyes {summary['eyes']}" if summary["face"] else "no face found",
                 "HEAD DROP" if summary["head_drop"] else "head up",
                 f"camera score {summary['score']:.2f}  quality {summary['quality']:.2f}"]
        cv2.rectangle(img, (0, 0), (img.shape[1], 30 * len(lines) + 12), (30, 30, 30), -1)
        for i, text in enumerate(lines):
            cv2.putText(img, text, (12, 30 + 30 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.75,
                        colour if i < 2 else (235, 235, 235), 2, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if not ok:
            raise RuntimeError("JPEG encoding failed")
        return buf.tobytes()
