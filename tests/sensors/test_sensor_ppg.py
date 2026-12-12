import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Evidence, Hint, SampleBatch
from cabinguard.sensors import synth
from cabinguard.sensors.ppg import PpgProcessor, analyse_window


def run(sig, drop=None, step=0.5):
    """Feed a signal batch by batch and evaluate twice a second, like the adapter does."""
    proc = PpgProcessor()
    out: list[tuple[float, Evidence]] = []
    batches = synth.to_batches(sig, batch_s=step, drop=drop)
    by_time = {round(b.t - sig.t0, 3): b for b in batches}
    t = 0.0
    while t < sig.n / sig.fs:
        batch = by_time.get(round(t, 3))
        if batch is not None:
            proc.push(batch)
        now = sig.t0 + t + step
        out.append((now - sig.t0, proc.evaluate(now)))
        t = round(t + step, 3)
    return out


def after(out, t0):
    return [e for t, e in out if t >= t0]


@pytest.mark.parametrize("bpm", [45, 52, 60, 72, 90, 110, 130, 145, 160])
@pytest.mark.parametrize("seed", [0, 1])
def test_heart_rate_is_within_three_bpm_on_clean_pulses(bpm, seed):
    sig = synth.ppg_normal(duration_s=12.0, bpm=bpm, seed=seed)
    red = np.asarray(sig.channels["red"])[-int(8 * sig.fs) :]
    feats = analyse_window(red, sig.fs)
    assert feats.hr_bpm is not None
    assert abs(feats.hr_bpm - bpm) <= 3.0


def test_normal_pulse_is_trusted_and_quiet():
    out = run(synth.ppg_normal(duration_s=40.0, bpm=75, seed=4))
    steady = after(out, 10.0)
    assert all(e.family is Family.CARDIAC for _, e in out)
    assert max(e.score for e in steady) < 0.1
    assert min(e.sqi for e in steady) > 0.6
    assert all(e.hint is Hint.NONE for e in steady)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_pulse_loss_with_contact_fires(seed):
    out = run(synth.ppg_pulse_loss(duration_s=40.0, loss_at_s=15.0, seed=seed))
    assert max(e.score for t, e in out if 5.0 <= t < 15.0) < 0.1
    late = after(out, 28.0)
    assert min(e.score for e in late) > 0.8
    assert all(e.hint is Hint.PULSE_LOSS for e in late)
    assert min(e.sqi for e in late) > 0.5


@pytest.mark.parametrize(
    "level,flicker", [(45.0, 1.5), (8.0, 0.5), (200.0, 0.0), (200.0, 1.5), (255.0, 0.0)]
)
def test_finger_off_dark_or_bright_is_no_signal_not_emergency(level, flicker):
    out = run(synth.ppg_finger_off(duration_s=30.0, level=level, flicker=flicker, seed=1))
    assert max(e.score for _, e in out) < 0.05
    assert max(e.sqi for e in after(out, 2.0)) < 0.2


def test_lifting_the_finger_lowers_sqi_and_never_raises_score():
    out = run(synth.ppg_finger_lifted(duration_s=40.0, lift_at_s=15.0, seed=3))
    assert max(e.score for _, e in out) < 0.05
    assert max(e.sqi for e in after(out, 17.0)) < 0.2


def test_pressing_and_sliding_finger_is_distrusted():
    out = run(synth.ppg_motion_artifact(duration_s=30.0, seed=2))
    assert max(e.score for _, e in out) < 0.1
    assert max(e.sqi for e in after(out, 8.0)) < 0.35


def test_sustained_extreme_tachycardia_fires():
    out = run(synth.ppg_tachycardia(duration_s=40.0, bpm=195.0, seed=1))
    late = after(out, 25.0)
    assert min(e.score for e in late) > 0.8
    assert all(e.hint is Hint.PULSE_LOSS for e in late)


def test_fast_but_plausible_rate_does_not_fire():
    out = run(synth.ppg_normal(duration_s=40.0, bpm=150.0, seed=1))
    assert max(e.score for _, e in out) < 0.1


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_random_noise_never_fires(seed):
    rng = np.random.default_rng(seed)
    sig = synth.Signal("ppg", 30.0, 0.0, {"red": np.clip(rng.normal(150, 20, 900), 0, 255)})
    out = run(sig)
    assert max(e.score for _, e in out) < 0.05
    assert max(e.sqi for _, e in out) < 0.3


def test_dropout_gives_no_signal_while_data_is_missing_and_no_alarm():
    out = run(synth.ppg_normal(duration_s=40.0, seed=5), drop=(15.0, 22.0))
    gap = [e for t, e in out if 16.5 <= t <= 22.0]
    assert gap and max(e.sqi for e in gap) == 0.0
    assert max(e.score for _, e in out) < 0.05
    assert min(e.sqi for e in after(out, 32.0)) > 0.6


def test_pulse_loss_inside_a_dropout_needs_fresh_data_again():
    sig = synth.ppg_pulse_loss(duration_s=40.0, loss_at_s=15.0, seed=0)
    out = run(sig, drop=(14.0, 30.0))
    gap = [e for t, e in out if 15.5 <= t <= 30.0]
    assert max(e.score for e in gap) == 0.0


def test_no_data_at_all_is_no_signal():
    ev = PpgProcessor().evaluate(12.0)
    assert (ev.score, ev.sqi, ev.t) == (0.0, 0.0, 12.0)


def test_ignores_imu_batches_and_wrong_channels():
    proc = PpgProcessor()
    proc.push(SampleBatch("imu", 50.0, 0.0, {"ax": (0.0,), "ay": (0.0,), "az": (9.8,)}))
    proc.push(SampleBatch("ppg", 30.0, 0.0, {"green": (100.0,) * 30}))
    assert proc.evaluate(1.0).sqi == 0.0


def test_too_low_frame_rate_is_no_signal():
    sig = synth.ppg_normal(duration_s=30.0, fs=10.0, seed=0)
    slow = synth.Signal("ppg", 6.0, 0.0, {"red": sig.channels["red"][::2][:180]})
    out = run(slow)
    assert max(e.sqi for _, e in out) == 0.0


finite = st.floats(allow_nan=False, allow_infinity=False, width=64)


@settings(max_examples=60, deadline=None)
@given(
    fs=st.floats(min_value=0.5, max_value=1000.0),
    chunks=st.lists(st.lists(finite, min_size=1, max_size=300), min_size=1, max_size=6),
    gaps=st.lists(st.floats(min_value=-1.0, max_value=3.0), min_size=6, max_size=6),
)
def test_score_and_sqi_stay_in_range_for_arbitrary_input(fs, chunks, gaps):
    proc = PpgProcessor()
    t = 100.0
    for chunk, gap in zip(chunks, gaps, strict=False):
        proc.push(SampleBatch("ppg", fs, t, {"red": tuple(chunk)}))
        t += len(chunk) / fs + gap
        ev = proc.evaluate(t)
        assert 0.0 <= ev.score <= 1.0
        assert 0.0 <= ev.sqi <= 1.0
