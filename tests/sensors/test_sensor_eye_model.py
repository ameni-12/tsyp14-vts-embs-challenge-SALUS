"""The trained eye open/closed model in models/eye and how the webcam analyser uses it."""

import json
import shutil

import cv2
import numpy as np
import pytest

from salus.sensors.camera import HaarAnalyser
from salus.sensors.eye_model import MODEL_DIR, EyeModel


def _open_eye():
    img = np.full((40, 40), 180, np.uint8)
    cv2.ellipse(img, (20, 20), (14, 8), 0, 0, 360, 230, -1)
    cv2.circle(img, (20, 20), 6, 30, -1)
    return img


def _closed_eye():
    img = np.full((40, 40), 180, np.uint8)
    cv2.line(img, (6, 22), (34, 22), 60, 2)
    return img


@pytest.fixture(scope="module")
def model():
    m = EyeModel.load()
    assert m is not None, "models/eye must hold the eye model and its card"
    return m


def test_drawn_open_and_closed_eyes_are_told_apart(model):
    assert model.p_open(_open_eye()) > model.threshold_open
    assert model.p_open(_closed_eye()) < model.threshold_open


def test_blank_patch_gives_no_reading(model):
    assert model.p_open(np.full((40, 40), 9, np.uint8)) is None


def test_face_outside_the_frame_gives_no_reading(model):
    assert model.eyes_closed(np.zeros((50, 50), np.uint8), (40, 40, 100, 100)) is None


def _copy(tmp_path, **change):
    shutil.copy(MODEL_DIR / "eye_state.onnx", tmp_path / "eye_state.onnx")
    card = json.loads((MODEL_DIR / "model_card.json").read_text())
    card.update(change)
    (tmp_path / "model_card.json").write_text(json.dumps(card))
    return tmp_path


@pytest.mark.parametrize(
    "change",
    [{"onnx_sha256": "0" * 64}, {"eye_crop_sha256": "0" * 64}, {"threshold_open": 2.0}],
)
def test_model_not_matching_its_card_or_the_crop_code_is_refused(tmp_path, change):
    assert EyeModel.load(_copy(tmp_path, **change)) is None


def test_missing_model_is_not_an_error(tmp_path):
    assert EyeModel.load(tmp_path) is None


class _Fixed:
    def __init__(self, answer):
        self.answer = answer

    def eyes_closed(self, grey, face):
        return self.answer


@pytest.mark.parametrize("answer", [True, False])
def test_analyser_reports_the_model_answer(answer):
    haar = HaarAnalyser(eye_model=_Fixed(answer))
    assert haar._eyes_closed(np.zeros((200, 200), np.uint8), (50, 50, 100, 100)) is answer


def test_analyser_falls_back_to_the_proxy_when_no_eye_is_readable():
    haar = HaarAnalyser(eye_model=_Fixed(None))
    # The proxy has no history yet, so the eye state is unknown rather than "closed".
    assert haar._eyes_closed(np.zeros((200, 200), np.uint8), (50, 50, 100, 100)) is None
