import inspect

import numpy as np
import pytest

from cabinguard.protocol.ids import Family
from cabinguard.sensors import camera
from cabinguard.sensors.camera import HaarAnalyser, LandmarkerAnalyser, WebcamMonitor
from cabinguard.sensors.face import FaceObservation, FaceTracker


class FakeCapture:
    def __init__(self, frames):
        self.frames = list(frames)
        self.released = False

    def read(self):
        if not self.frames:
            return False, None
        return True, self.frames.pop(0)

    def release(self):
        self.released = True


class FakeAnalyser:
    def __init__(self):
        self.closed = False
        self.seen = 0

    def __call__(self, frame, t):
        self.seen += 1
        return FaceObservation(True, float(frame.mean()), ear=0.3, pitch_deg=0.0)

    def close(self):
        self.closed = True


def grey(level, shape=(240, 320, 3)):
    return np.full(shape, level, dtype=np.uint8)


def test_haar_finds_no_face_in_a_blank_or_noisy_frame():
    haar = HaarAnalyser()
    obs = haar(grey(90), 0.0)
    assert obs.face is False and obs.brightness == pytest.approx(90.0)
    rng = np.random.default_rng(0)
    noisy = rng.integers(0, 255, (480, 640, 3), dtype=np.uint8)
    assert haar(noisy, 0.1).face is False


def test_haar_rejects_non_images():
    with pytest.raises(ValueError):
        HaarAnalyser()(np.zeros((4,)), 0.0)


def test_landmarker_without_a_model_file_fails_clearly(tmp_path):
    with pytest.raises(FileNotFoundError):
        LandmarkerAnalyser(tmp_path / "face_landmarker.task")


def test_monitor_steps_frame_by_frame_into_evidence():
    cap, an = FakeCapture([grey(120)] * 3), FakeAnalyser()
    mon = WebcamMonitor(cap, an, FaceTracker())
    ev = [mon.step(0.1 * k) for k in range(3)]
    assert all(e.family is Family.RESPONSIVENESS for e in ev) and an.seen == 3
    with pytest.raises(RuntimeError):
        mon.step(0.4)
    mon.close()
    assert cap.released and an.closed


def test_camera_module_never_writes_or_sends_frames():
    src = inspect.getsource(camera)
    for forbidden in (
        "imwrite",
        "VideoWriter",
        "imencode",
        "imshow",
        "open(",
        "requests",
        "socket",
    ):
        assert forbidden not in src


def test_eye_proxy_is_unknown_until_eyes_were_reliably_seen():
    proxy = camera.EyeProxy(fps=10.0)
    # a driver whose eyes the cascade never finds: never "closed", only unknown
    assert all(proxy.update(False) is None for _ in range(400))


def test_eye_proxy_reports_closure_after_reliable_open_eyes():
    proxy = camera.EyeProxy(fps=10.0)
    for _ in range(100):
        assert proxy.update(True) in (None, False)
    assert proxy.update(True) is False
    assert all(proxy.update(False) is True for _ in range(30))
