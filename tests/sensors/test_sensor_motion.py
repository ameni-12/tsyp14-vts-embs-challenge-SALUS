import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Evidence, Hint, SampleBatch
from cabinguard.sensors import synth
from cabinguard.sensors.motion import MotionProcessor, rhythm_features


def run(sig, drop=None, step=0.5):
    proc = MotionProcessor()
    out: list[tuple[float, Evidence]] = []
    by_time = {round(b.t - sig.t0, 3): b for b in synth.to_batches(sig, step, drop)}
    t = 0.0
    while t < sig.n / sig.fs:
        batch = by_time.get(round(t, 3))
        if batch is not None:
            proc.push(batch)
        out.append((t + step, proc.evaluate(sig.t0 + t + step)))
        t = round(t + step, 3)
    return out


def after(out, t0, t1=1e9):
    return [e for t, e in out if t0 <= t < t1]


def without_gyro(sig):
    return synth.Signal("imu", sig.fs, sig.t0, {k: sig.channels[k] for k in ("ax", "ay", "az")})


@pytest.mark.parametrize("seed", range(6))
def test_ordinary_steering_never_fires(seed):
    out = run(synth.imu_steering(duration_s=60.0, seed=seed))
    assert all(e.family is Family.MOTION for _, e in out)
    assert max(e.score for _, e in out) < 0.1
    assert min(e.sqi for e in after(out, 4.0)) > 0.8


@pytest.mark.parametrize("seed", range(4))
def test_steering_without_gyroscope_never_fires(seed):
    out = run(without_gyro(synth.imu_steering(duration_s=60.0, seed=seed)))
    assert max(e.score for _, e in out) < 0.1


@pytest.mark.parametrize("seed", range(3))
def test_rough_road_vibration_does_not_fire(seed):
    out = run(synth.imu_steering(duration_s=40.0, seed=seed, road=4.0))
    assert max(e.score for _, e in out) < 0.1


def test_potholes_do_not_fire():
    sig = synth.imu_steering(duration_s=40.0, seed=3)
    rng = np.random.default_rng(3)
    az = sig.channels["az"].copy()
    for k in rng.choice(np.arange(100, len(az) - 10), size=25, replace=False):
        az[k : k + 3] += rng.uniform(-15.0, 15.0)
    out = run(synth.Signal("imu", sig.fs, 0.0, {**sig.channels, "az": az}))
    assert max(e.score for _, e in out) < 0.1


def test_parked_with_engine_idling_does_not_fire():
    out = run(synth.imu_parked(duration_s=40.0, seed=1))
    assert max(e.score for _, e in out) < 0.1


@pytest.mark.parametrize("hz", [3.5, 5.0, 7.0])
@pytest.mark.parametrize("seed", [0, 1])
def test_sustained_rhythmic_shaking_fires(hz, seed):
    out = run(synth.imu_rhythmic(duration_s=30.0, shake_hz=hz, onset_s=10.0, seed=seed))
    assert max(e.score for e in after(out, 0.0, 10.0)) < 0.1
    late = after(out, 16.0)
    assert min(e.score for e in late) > 0.8
    assert all(e.hint is Hint.RHYTHMIC_MOTION for e in late)


def test_slow_wobble_outside_the_band_does_not_fire():
    out = run(synth.imu_rhythmic(duration_s=30.0, shake_hz=1.5, onset_s=5.0, seed=0))
    assert max(e.score for _, e in out) < 0.1


def test_brief_shaking_does_not_fire():
    sig = synth.imu_rhythmic(duration_s=30.0, shake_hz=5.0, onset_s=10.0, seed=2)
    calm = synth.imu_steering(duration_s=30.0, seed=2)
    t = np.arange(sig.n) / sig.fs
    mix = {k: np.where(t < 11.0, sig.channels[k], calm.channels[k]) for k in sig.channels}
    out = run(synth.Signal("imu", sig.fs, 0.0, mix))
    assert max(e.score for _, e in out) < 0.5


def test_rhythm_features_find_the_shaking_frequency():
    sig = synth.imu_rhythmic(duration_s=10.0, shake_hz=5.0, onset_s=0.0, seed=0)
    acc = np.stack([sig.channels[k] for k in ("ax", "ay", "az")], axis=1)[-150:]
    rms, dominance, peak_hz = rhythm_features(acc, sig.fs)
    assert abs(peak_hz - 5.0) < 0.5 and rms > 1.0 and dominance > 0.5


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("gyro", [True, False])
def test_collapse_fires_and_holds_while_still(seed, gyro):
    sig = synth.imu_collapse(duration_s=30.0, collapse_at_s=10.0, seed=seed)
    out = run(sig if gyro else without_gyro(sig))
    assert max(e.score for e in after(out, 0.0, 10.0)) < 0.1
    late = after(out, 16.0)
    assert min(e.score for e in late) > 0.8
    assert all(e.hint is Hint.COLLAPSE for e in late)


def test_collapse_clears_when_steering_resumes():
    col = synth.imu_collapse(duration_s=40.0, collapse_at_s=10.0, seed=1)
    drive = synth.imu_steering(duration_s=40.0, seed=1)
    t = np.arange(col.n) / col.fs
    mix = {k: np.where(t < 20.0, col.channels[k], drive.channels[k]) for k in col.channels}
    out = run(synth.Signal("imu", col.fs, 0.0, mix))
    assert max(e.score for e in after(out, 16.0, 20.0)) > 0.8
    assert max(e.score for e in after(out, 23.0)) < 0.1


def test_dropout_is_no_signal_and_no_alarm():
    out = run(synth.imu_steering(duration_s=40.0, seed=2), drop=(10.0, 18.0))
    gap = after(out, 11.5, 18.0)
    assert gap and max(e.sqi for e in gap) == 0.0
    assert max(e.score for _, e in out) < 0.1


@pytest.mark.parametrize("seed", range(3))
def test_random_noise_does_not_fire(seed):
    rng = np.random.default_rng(seed)
    n = 1500
    ch = {k: rng.normal(0.0, 3.0, n) + (9.8 if k == "ay" else 0.0) for k in ("ax", "ay", "az")}
    out = run(synth.Signal("imu", 50.0, 0.0, ch))
    assert max(e.score for _, e in out) < 0.1


def test_no_data_and_wrong_batches_are_no_signal():
    proc = MotionProcessor()
    assert proc.evaluate(5.0).sqi == 0.0
    proc.push(SampleBatch("ppg", 30.0, 0.0, {"red": (100.0,) * 30}))
    proc.push(SampleBatch("imu", 50.0, 0.0, {"ax": (0.0,) * 50}))
    assert proc.evaluate(1.0).sqi == 0.0


def test_too_low_sample_rate_is_no_signal():
    sig = synth.imu_rhythmic(duration_s=30.0, fs=20.0, seed=0)
    slow = synth.Signal("imu", 10.0, 0.0, {k: v[::2] for k, v in sig.channels.items()})
    out = run(slow)
    assert max(e.sqi for _, e in out) == 0.0
    assert max(e.score for _, e in out) == 0.0


finite = st.floats(allow_nan=False, allow_infinity=False, width=64)


@settings(max_examples=60, deadline=None)
@given(
    fs=st.floats(min_value=0.5, max_value=1000.0),
    n=st.integers(min_value=1, max_value=200),
    data=st.data(),
    gyro=st.booleans(),
)
def test_score_and_sqi_stay_in_range_for_arbitrary_input(fs, n, data, gyro):
    proc = MotionProcessor()
    names = ("ax", "ay", "az", "gx", "gy", "gz") if gyro else ("ax", "ay", "az")
    t = 50.0
    for _ in range(data.draw(st.integers(min_value=1, max_value=5))):
        ch = {k: tuple(data.draw(st.lists(finite, min_size=n, max_size=n))) for k in names}
        proc.push(SampleBatch("imu", fs, t, ch))
        t += n / fs + data.draw(st.floats(min_value=-1.0, max_value=3.0))
        ev = proc.evaluate(t)
        assert 0.0 <= ev.score <= 1.0
        assert 0.0 <= ev.sqi <= 1.0
