import numpy as np
import pytest
from scipy.signal import butter, sosfiltfilt

from cabinguard.protocol.interfaces import MAX_BATCH_SAMPLES, SampleBatch
from cabinguard.sensors import synth


@pytest.mark.parametrize(
    "make",
    [
        synth.ppg_normal,
        synth.ppg_pulse_loss,
        synth.ppg_finger_off,
        synth.ppg_finger_lifted,
        synth.ppg_tachycardia,
        synth.ppg_motion_artifact,
    ],
)
def test_ppg_generators_are_deterministic_for_a_seed(make):
    a = make(duration_s=20.0, seed=3)
    b = make(duration_s=20.0, seed=3)
    c = make(duration_s=20.0, seed=4)
    np.testing.assert_array_equal(a.channels["red"], b.channels["red"])
    assert not np.array_equal(a.channels["red"], c.channels["red"])
    assert a.kind == "ppg"
    assert len(a.channels["red"]) == int(20.0 * a.fs)


@pytest.mark.parametrize(
    "make",
    [synth.imu_steering, synth.imu_rhythmic, synth.imu_collapse, synth.imu_parked],
)
def test_imu_generators_are_deterministic_and_carry_gravity(make):
    a = make(duration_s=20.0, seed=3)
    b = make(duration_s=20.0, seed=3)
    np.testing.assert_array_equal(a.channels["ax"], b.channels["ax"])
    assert set(a.channels) == {"ax", "ay", "az", "gx", "gy", "gz"}
    magnitude = np.sqrt(sum(np.asarray(a.channels[k]) ** 2 for k in ("ax", "ay", "az")))
    assert 8.0 < float(np.median(magnitude)) < 11.5


def test_normal_pulse_carries_its_rate_as_the_dominant_frequency():
    sig = synth.ppg_normal(duration_s=30.0, bpm=90.0, seed=1)
    red = np.asarray(sig.channels["red"])
    spectrum = np.abs(np.fft.rfft(red - red.mean()))
    freqs = np.fft.rfftfreq(len(red), 1.0 / sig.fs)
    band = (freqs > 0.7) & (freqs < 3.5)
    peak_hz = freqs[band][np.argmax(spectrum[band])]
    assert abs(peak_hz * 60.0 - 90.0) < 3.0


def test_rhythmic_shaking_concentrates_power_at_its_frequency():
    sig = synth.imu_rhythmic(duration_s=20.0, shake_hz=5.0, seed=1)
    ax = np.asarray(sig.channels["ax"])
    spectrum = np.abs(np.fft.rfft(ax - ax.mean()))
    freqs = np.fft.rfftfreq(len(ax), 1.0 / sig.fs)
    tail = freqs > 1.0
    assert abs(freqs[tail][np.argmax(spectrum[tail])] - 5.0) < 0.2


def test_to_batches_splits_a_signal_into_valid_contiguous_batches():
    sig = synth.ppg_normal(duration_s=40.0, seed=0, t0=100.0)
    batches = synth.to_batches(sig, batch_s=1.0)
    assert all(isinstance(b, SampleBatch) for b in batches)
    assert all(b.n <= MAX_BATCH_SAMPLES for b in batches)
    assert sum(b.n for b in batches) == len(sig.channels["red"])
    assert batches[0].t == pytest.approx(100.0)
    assert batches[1].t == pytest.approx(100.0 + batches[0].n / sig.fs)


def test_to_batches_can_drop_a_span_to_simulate_a_dropout():
    sig = synth.ppg_normal(duration_s=20.0, seed=0)
    batches = synth.to_batches(sig, batch_s=1.0, drop=(5.0, 9.0))
    times = [b.t for b in batches]
    assert not any(5.0 <= t < 9.0 for t in times)
    assert sum(b.n for b in batches) < len(sig.channels["red"])


def test_generators_reject_nonsense_arguments():
    with pytest.raises(ValueError):
        synth.ppg_normal(duration_s=-1.0)
    with pytest.raises(ValueError):
        synth.imu_rhythmic(duration_s=10.0, fs=5.0)


def test_to_batches_rejects_a_non_positive_batch_length():
    sig = synth.ppg_normal(duration_s=5.0, seed=0)
    with pytest.raises(ValueError):
        synth.to_batches(sig, batch_s=0.0)


def test_pulse_loss_keeps_contact_level_but_removes_the_pulsatile_part():
    sig = synth.ppg_pulse_loss(duration_s=30.0, loss_at_s=10.0, seed=2)
    red = np.asarray(sig.channels["red"])
    fs = int(sig.fs)
    before, after = red[2 * fs : 9 * fs], red[20 * fs : 27 * fs]
    assert abs(after.mean() - before.mean()) < 5.0
    sos = butter(2, [0.7, 3.5], btype="band", fs=sig.fs, output="sos")
    pulsatile = sosfiltfilt(sos, red)
    before_ac, after_ac = pulsatile[2 * fs : 9 * fs], pulsatile[20 * fs : 27 * fs]
    assert after_ac.std() < 0.2 * before_ac.std()


def test_collapse_ends_with_the_wheel_held_still():
    sig = synth.imu_collapse(duration_s=20.0, collapse_at_s=8.0, seed=2)
    gz = np.asarray(sig.channels["gz"])
    assert np.abs(gz[int(10 * sig.fs) :]).max() < 0.1
    assert np.abs(gz[int(8 * sig.fs) : int(8.5 * sig.fs)]).max() > 1.0


def test_steering_road_roughness_scales_vibration():
    smooth = synth.imu_steering(duration_s=20.0, seed=1, road=1.0).channels["az"]
    rough = synth.imu_steering(duration_s=20.0, seed=1, road=4.0).channels["az"]
    assert np.diff(rough).std() > 3.0 * np.diff(smooth).std()
