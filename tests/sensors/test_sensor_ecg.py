"""Synthetic ECG and the trained beat model (models/ecg_rhythm)."""

import json
import shutil

import numpy as np
import pytest

from salus.sensors import ecg


@pytest.fixture(scope="module")
def model():
    m = ecg.BeatModel.load()
    assert m is not None, "models/ecg_rhythm must hold the ONNX model and its card"
    return m


def _rhythm(n, pvc_every=0):
    rr, pvc = [], []
    for i in range(n):
        if pvc_every and i % pvc_every == pvc_every - 2:
            rr.append(0.5)
            pvc.append(True)
        elif pvc_every and i % pvc_every == pvc_every - 1:
            rr.append(1.1)  # compensatory pause
            pvc.append(False)
        else:
            rr.append(0.8)
            pvc.append(False)
    return rr, pvc


def test_synthetic_normal_beats_are_labelled_normal(model):
    labels = [lab for _, lab in ecg.classify_segment(model, ecg.synthesize(*_rhythm(30), seed=3))]
    assert len(labels) == 28 and labels.count("N") >= 27


def test_synthetic_ventricular_beats_are_labelled_ventricular(model):
    seg = ecg.synthesize(*_rhythm(40, pvc_every=4), seed=4)
    truth = dict(zip(seg.r_index.tolist(), seg.kinds, strict=True))
    pairs = [(truth[i], lab) for i, lab in ecg.classify_segment(model, seg)]
    v = [lab for kind, lab in pairs if kind == "V"]
    assert v and v.count("V") >= 0.9 * len(v)


def test_monitor_summarises_the_last_30_seconds(model):
    mon = ecg.EcgMonitor(model)
    mon.push(ecg.synthesize(*_rhythm(30, pvc_every=5), seed=5), t0=100.0)
    s = mon.summary(130.0)
    assert s.beats > 20 and s.counts["V"] > 0 and 60 < s.hr_bpm < 90
    assert 0 < s.ventricular_pct < 40
    assert mon.summary(200.0).beats == 0


def test_rhythm_says_mostly_normal_beats(model):
    from salus.protocol.sealed import EcgRhythm

    mon = ecg.EcgMonitor(model)
    mon.push(ecg.synthesize(*_rhythm(40), seed=6), t0=100.0)
    assert mon.summary(130.0).rhythm is EcgRhythm.NORMAL_BEATS


def test_rhythm_flags_frequent_ventricular_beats(model):
    from salus.protocol.sealed import EcgRhythm

    mon = ecg.EcgMonitor(model)
    mon.push(ecg.synthesize(*_rhythm(40, pvc_every=5), seed=5), t0=100.0)
    assert mon.summary(130.0).rhythm is EcgRhythm.FREQUENT_VENTRICULAR


def test_rhythm_says_no_beats_once_beats_stop(model):
    from salus.protocol.sealed import EcgRhythm

    mon = ecg.EcgMonitor(model)
    assert mon.summary(0.0).rhythm is EcgRhythm.NOT_MEASURED  # nothing seen yet
    mon.push(ecg.synthesize(*_rhythm(30), seed=5), t0=100.0)
    assert mon.summary(200.0).rhythm is EcgRhythm.NO_BEATS


@pytest.mark.parametrize("bad", [([], []), ([0.8], []), ([0.1], [False])])
def test_synthesize_refuses_bad_rhythms(bad):
    with pytest.raises(ValueError):
        ecg.synthesize(*bad)


def test_model_not_matching_its_card_is_refused(tmp_path):
    shutil.copy(ecg.MODEL_DIR / ecg.ONNX_FILE, tmp_path / ecg.ONNX_FILE)
    card = json.loads((ecg.MODEL_DIR / "model_card.json").read_text())
    card["files_sha256"][ecg.ONNX_FILE] = "0" * 64
    (tmp_path / "model_card.json").write_text(json.dumps(card))
    assert ecg.BeatModel.load(tmp_path) is None
    assert ecg.BeatModel.load(tmp_path / "missing") is None


def test_bandpass_removes_baseline_wander():
    t = np.arange(int(10 * ecg.FS)) / ecg.FS
    assert np.abs(ecg.bandpass(np.sin(2 * np.pi * 0.1 * t))[360:-360]).max() < 0.2
