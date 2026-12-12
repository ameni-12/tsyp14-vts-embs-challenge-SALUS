"""Eye patches for the trained eye-state model."""

import numpy as np
import pytest

from salus.sensors import eye_crop as ec


def test_two_eye_boxes_sit_in_the_upper_face():
    left, right = ec.eye_boxes((100, 50, 200, 200))
    for x, y, w, h in (left, right):
        assert w == h == 56
        assert 50 <= y and y + h <= 50 + 0.6 * 200
    assert left[0] < right[0]


def test_crop_refuses_boxes_outside_the_image_or_too_small():
    grey = np.zeros((100, 100), np.uint8)
    assert ec.crop(grey, (10, 10, 30, 30)).shape == (30, 30)
    assert ec.crop(grey, (80, 80, 30, 30)) is None
    assert ec.crop(grey, (-1, 10, 30, 30)) is None
    assert ec.crop(grey, (10, 10, 8, 8)) is None


def test_prepare_gives_standardised_patch_of_fixed_size():
    patch = np.random.default_rng(0).integers(0, 255, (57, 61)).astype(np.uint8)
    out = ec.prepare(patch)
    assert out.shape == (ec.PATCH, ec.PATCH) and out.dtype == np.float32
    assert abs(float(out.mean())) < 1e-4 and float(out.std()) == pytest.approx(1.0, abs=1e-3)


def test_prepare_ignores_brightness_and_contrast():
    patch = np.random.default_rng(1).integers(50, 150, (40, 40)).astype(np.float32)
    assert np.allclose(ec.prepare(patch), ec.prepare(2.0 * patch + 30.0), atol=1e-3)


@pytest.mark.parametrize("bad", [np.full((40, 40), 128, np.uint8), np.zeros((5, 5), np.uint8)])
def test_blank_or_tiny_patches_are_refused(bad):
    assert ec.prepare(bad) is None


def test_kaggle_notebook_embeds_the_current_crop_code():
    import importlib.util
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("build_eye", root / "scripts/build_eye_notebook.py")
    build_eye = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_eye)
    on_disk = json.loads((root / "notebooks/salus_eye_state.ipynb").read_text())
    assert on_disk == build_eye.build(), "rerun scripts/build_eye_notebook.py"
