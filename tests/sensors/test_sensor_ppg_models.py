"""The trained pulse models in models/ppg and how the pulse processor uses them."""

import json

import numpy as np
import pytest
from test_sensor_ppg_features import _pulse

from salus.protocol.interfaces import SampleBatch
from salus.sensors import ppg
from salus.sensors.ppg_models import MODEL_DIR, QUALITY_FILE, RHYTHM_FILE, PulseModels, load

FS = 30.0


def _camera(x):
    return 200.0 - 1.5 * x  # fingertip red level: pulsatile part about 1 % of DC, falls at systole


@pytest.fixture(scope="module")
def models():
    m = PulseModels.from_dir()
    assert m.quality is not None and m.rhythm is not None, "models/ppg must hold both models"
    return m


def test_clean_regular_pulse_is_good_and_regular(models):
    a = models.assess(_camera(_pulse(FS, bpm=72.0)), FS)
    assert a.good and a.p_irregular < 0.2


def test_irregular_pulse_scores_irregular(models):
    a = models.assess(_camera(_pulse(FS, bpm=80.0, jitter=0.35, seed=3)), FS)
    assert a.good and a.p_irregular > 0.8


def test_noise_is_poor_and_rhythm_is_not_judged(models):
    a = models.assess(200.0 + np.random.default_rng(0).normal(size=300), FS)
    assert not a.good and a.p_irregular is None


def _copy(tmp_path, **change):
    for name in (QUALITY_FILE, RHYTHM_FILE):
        model = json.loads((MODEL_DIR / name).read_text())
        model.update(change)
        (tmp_path / name).write_text(json.dumps(model))
    return tmp_path


@pytest.mark.parametrize(
    "change",
    [{"features_sha256": "0" * 64}, {"coef": [1.0]}, {"threshold": 1.5}, {"features": ["x"]}],
)
def test_stale_or_malformed_models_are_refused(tmp_path, change):
    assert load(_copy(tmp_path, **change) / QUALITY_FILE) is None
    assert not PulseModels.from_dir(tmp_path).available


def test_missing_models_leave_the_pipeline_as_before(tmp_path):
    assert load(tmp_path / QUALITY_FILE) is None
    assert PulseModels.from_dir(tmp_path).assess(np.ones(300), FS) is None


def _feed(proc, x, t0=0.0):
    proc.push(SampleBatch("ppg", FS, t0, {"red": tuple(float(v) for v in x)}))
    return proc.evaluate(t0 + len(x) / FS)


class _Poor(PulseModels):
    def __init__(self):
        super().__init__({"threshold": 0.5}, None)

    def assess(self, absorbance, fs):
        from salus.sensors.ppg_models import Assessment

        return Assessment(0.1, False, None)


def test_processor_reports_the_assessment_with_the_real_models(models):
    proc = ppg.PpgProcessor(models=models)
    ev = _feed(proc, _camera(_pulse(FS, seconds=12.0, bpm=72.0)))
    assert ev.sqi > 0.0
    assert proc.last_assessment is not None and proc.last_assessment.good


def test_poor_window_only_lowers_trust_never_the_score(models):
    x = _camera(_pulse(FS, seconds=12.0, bpm=72.0))
    trusted = _feed(ppg.PpgProcessor(models=models), x)
    doubted = _feed(ppg.PpgProcessor(models=_Poor()), x)
    assert trusted.sqi > 0.0
    assert doubted.score == trusted.score
    assert doubted.sqi == pytest.approx(ppg.POOR_WINDOW_TRUST * trusted.sqi)


@pytest.mark.parametrize("fs", [25.0, 30.0, 50.0])
def test_a_steady_pulse_is_regular_at_any_sample_rate(fs):
    """The pulse board sends 25 Hz: resampling must not turn the baseline into edge spikes."""
    from salus.sensors import synth
    from salus.sensors.ppg_models import default_models

    red = np.asarray(synth.ppg_normal(30.0, bpm=78.0, fs=fs, seed=7).channels["red"])
    a = default_models().assess(red[int(10 * fs):int(20 * fs)], fs)
    assert a is not None and a.good and a.p_irregular < 0.5


def test_an_irregular_pulse_still_reads_irregular_at_the_boards_rate(models):
    a = models.assess(_camera(_pulse(25.0, jitter=0.35, seed=3)), 25.0)
    assert a.good and a.p_irregular > 0.8
