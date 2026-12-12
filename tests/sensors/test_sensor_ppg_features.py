"""Pulse features used by the Kaggle notebook and the runtime models."""

import numpy as np
import pytest

from salus.sensors import ppg_features as pf


def _pulse(fs, seconds=10.0, bpm=72.0, jitter=0.0, seed=0):
    """Pulse-up synthetic wave: one Gaussian systolic bump per beat."""
    rng = np.random.default_rng(seed)
    t = np.arange(0, seconds, 1.0 / fs)
    x = np.zeros_like(t)
    beat = 0.3
    while beat < seconds:
        x += np.exp(-0.5 * ((t - beat) / 0.08) ** 2)
        beat += (60.0 / bpm) * (1.0 + jitter * rng.uniform(-1, 1))
    return x


def _f(vec, name):
    return vec[pf.FEATURE_NAMES.index(name)]


def test_vector_has_one_value_per_name():
    v = pf.extract(_pulse(30.0), 30.0)
    assert v.shape == (len(pf.FEATURE_NAMES),)
    assert np.all(np.isfinite(v))


@pytest.mark.parametrize("fs", [30.0, 100.0, 125.0])
def test_heart_rate_is_found_at_any_input_rate(fs):
    v = pf.extract(_pulse(fs, bpm=72.0), fs)
    assert _f(v, "hr_spectral_bpm") == pytest.approx(72.0, abs=4.0)
    assert _f(v, "hr_beats_bpm") == pytest.approx(72.0, abs=4.0)
    assert _f(v, "enough_beats") == 1.0


def test_irregular_rhythm_raises_beat_variability():
    regular = pf.extract(_pulse(30.0, jitter=0.0), 30.0)
    irregular = pf.extract(_pulse(30.0, jitter=0.35, seed=3), 30.0)
    assert _f(irregular, "ibi_cv") > 3 * _f(regular, "ibi_cv") + 0.05
    assert _f(irregular, "ibi_big_jump_fraction") > _f(regular, "ibi_big_jump_fraction")


def test_noise_has_poor_morphology_and_dominance():
    clean = pf.extract(_pulse(30.0), 30.0)
    noise = pf.extract(np.random.default_rng(1).normal(size=300), 30.0)
    assert _f(clean, "template_correlation") > 0.9
    assert _f(noise, "spectral_dominance") < _f(clean, "spectral_dominance")
    assert _f(noise, "spectral_entropy") > _f(clean, "spectral_entropy")


def test_scale_and_offset_do_not_change_features():
    x = _pulse(30.0)
    assert np.allclose(pf.extract(x, 30.0), pf.extract(1000.0 + 37.0 * x, 30.0))


def test_absorbance_signal_is_turned_pulse_up():
    raw = 200.0 - _pulse(30.0)  # camera red level falls at systole
    assert np.allclose(pf.extract(pf.pulse_up(raw), 30.0), pf.extract(_pulse(30.0), 30.0))


@pytest.mark.parametrize("bad", [np.zeros(300), np.full(300, np.nan), np.ones(100)])
def test_unusable_windows_give_none(bad):
    assert pf.extract(bad, 30.0) is None


def test_windows_cut_a_long_recording():
    x = np.arange(35 * 125)
    cuts = list(pf.windows(x, 125.0))
    assert [round(t) for t, _ in cuts] == [0, 10, 20]
    assert all(len(w) == 1250 for _, w in cuts)


def test_exported_model_gives_probability_and_rejects_other_features():
    n = len(pf.FEATURE_NAMES)
    model = {"features": list(pf.FEATURE_NAMES), "mean": [0.0] * n, "scale": [1.0] * n,
             "coef": [0.0] * n, "intercept": 0.0}
    assert pf.predict_proba(model, np.ones(n)) == pytest.approx(0.5)
    with pytest.raises(ValueError):
        pf.predict_proba({**model, "features": ["other"]}, np.ones(n))


def test_kaggle_notebook_embeds_the_current_feature_code():
    import importlib.util
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("build_nb", root / "scripts/build_ppg_notebook.py")
    build_nb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_nb)
    on_disk = json.loads((root / "notebooks/salus_ppg_quality_rhythm.ipynb").read_text())
    assert on_disk == build_nb.build(), "rerun scripts/build_ppg_notebook.py"
