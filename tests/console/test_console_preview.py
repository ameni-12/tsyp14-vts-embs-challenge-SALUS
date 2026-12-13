"""The webcam preview: throttled, drawn on, JPEG in memory only; a failing preview never
stops the camera."""

import numpy as np

from salus.console.preview import CameraPreview
from salus.protocol.ids import Family
from salus.protocol.interfaces import Evidence
from salus.sensors.camera import WebcamMonitor
from salus.sensors.face import FaceObservation, FaceTracker

FRAME = np.full((480, 640, 3), 90, np.uint8)
OPEN = FaceObservation(face=True, brightness=90.0, eyes_closed=False, face_cy=0.5)
QUIET = Evidence(Family.RESPONSIVENESS, "webcam", 0.0, 0.0, 0.9)


def test_the_preview_is_throttled_and_keeps_only_the_latest_jpeg():
    t = [0.0]
    preview = CameraPreview(fps=10.0, clock=lambda: t[0])
    assert preview.latest() == (0, None) and preview.summary is None
    for step in range(30):  # 1 s of 30 fps
        t[0] = step / 30
        preview.offer(FRAME, OPEN, QUIET, (100, 100, 150, 150))
    seq, jpeg = preview.latest()
    assert 9 <= seq <= 11 and jpeg.startswith(b"\xff\xd8")
    assert preview.summary == {"face": True, "eyes": "open", "head_drop": False, "score": 0.0,
                               "quality": 0.9, "hint": "none"}


class _Capture:
    def read(self):
        return True, FRAME.copy()

    def release(self):
        pass


class _Analyser:
    last_box = (1, 2, 3, 4)

    def __call__(self, frame, t):
        return OPEN

    def close(self):
        pass


def test_the_monitor_hands_each_frame_to_the_preview_and_survives_its_failure():
    seen = []
    monitor = WebcamMonitor(_Capture(), _Analyser(), FaceTracker(),
                            preview=lambda f, o, e, b: seen.append((f.shape, o, b)))
    monitor.step(1.0)
    assert seen == [((480, 640, 3), OPEN, (1, 2, 3, 4))]

    def broken(*_):
        raise RuntimeError("encoder gone")

    monitor.preview = broken
    assert monitor.step(1.1).family is Family.RESPONSIVENESS  # the camera keeps working
