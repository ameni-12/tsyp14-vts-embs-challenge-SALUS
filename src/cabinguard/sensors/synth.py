"""Deterministic synthetic phone signals for tests and benchmarks.

Every generator takes a seed and returns the same samples for the same arguments.
These are models, not recordings: amplitudes are plausible orders of magnitude for a
fingertip on a phone camera with the torch on, and for a phone clipped to a steering wheel.
They have NOT been fitted to real data.

PPG: "red" is the mean red level of a camera frame on a 0..255 scale.
IMU: accelerometer in m/s^2 (specific force, so a phone at rest reads ~9.81 up),
gyroscope in rad/s. The phone sits on the wheel face: x along the rim, y up the wheel
plane, z out of the wheel towards the driver. Turning the wheel by angle theta rotates
gravity in the x-y plane and shows up on gz.
"""

from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, sosfiltfilt

from cabinguard.protocol.interfaces import MAX_BATCH_SAMPLES, SampleBatch

G = 9.81
WHEEL_TILT_RAD = np.deg2rad(25.0)  # wheel plane leans back from vertical
PPG_FS = 30.0  # typical phone camera frame rate
IMU_FS = 50.0  # typical browser DeviceMotion rate
PPG_DC_CONTACT = 190.0  # fingertip over lens with torch: bright, red-dominant
PPG_AC_AMPLITUDE = 1.6  # ~1-2 % pulsatile modulation of the DC level


@dataclass(frozen=True)
class Signal:
    kind: str
    fs: float
    t0: float
    channels: dict[str, np.ndarray]

    @property
    def n(self) -> int:
        return len(next(iter(self.channels.values())))


def _check(duration_s: float, fs: float, min_fs: float) -> int:
    if not np.isfinite(duration_s) or duration_s <= 0:
        raise ValueError(f"duration must be positive, got {duration_s}")
    if not np.isfinite(fs) or not min_fs <= fs <= 1000.0:
        raise ValueError(f"sample rate must be {min_fs}..1000 Hz, got {fs}")
    return int(duration_s * fs)


def _lowpass_noise(rng: np.random.Generator, n: int, fs: float, cutoff: float) -> np.ndarray:
    """Unit-variance noise band-limited below cutoff Hz."""
    raw = rng.standard_normal(n + 64)
    sos = butter(2, cutoff, btype="low", fs=fs, output="sos")
    out = sosfiltfilt(sos, raw)[32:-32]
    return out / (out.std() + 1e-12)


def _bandpass_noise(rng: np.random.Generator, n: int, fs: float, lo: float, hi: float):
    raw = rng.standard_normal(n + 64)
    sos = butter(2, [lo, min(hi, 0.45 * fs)], btype="band", fs=fs, output="sos")
    out = sosfiltfilt(sos, raw)[32:-32]
    return out / (out.std() + 1e-12)


# ---------------------------------------------------------------- PPG


def _pulse_wave(rng: np.random.Generator, t: np.ndarray, bpm: float) -> np.ndarray:
    """Pulsatile waveform with mild heart-rate variability, peak amplitude ~1.

    HRV: 3 % respiratory sinus arrhythmia at 0.25 Hz plus 0.5 % slow random drift, so the
    mean rate over any 8 s window stays within ~1 % of `bpm` (tests compare against `bpm`).
    """
    fs = 1.0 / (t[1] - t[0]) if len(t) > 1 else PPG_FS
    hrv = 0.03 * np.sin(2 * np.pi * 0.25 * t) + 0.005 * _lowpass_noise(rng, len(t), fs, 0.1)
    phase = 2 * np.pi * np.cumsum(bpm / 60.0 * (1.0 + hrv)) / fs
    wave = np.cos(phase) + 0.4 * np.cos(2 * phase - 1.0) + 0.15 * np.cos(3 * phase - 2.0)
    return wave / 1.4


def _ppg(t: np.ndarray, dc: np.ndarray, ac: np.ndarray, rng, noise: float) -> np.ndarray:
    red = dc + ac + noise * rng.standard_normal(len(t))
    return np.clip(red, 0.0, 255.0)


def _contact_dc(rng, t: np.ndarray, fs: float) -> np.ndarray:
    breathing = 0.6 * np.sin(2 * np.pi * 0.25 * t + rng.uniform(0, 2 * np.pi))
    drift = 0.8 * _lowpass_noise(rng, len(t), fs, 0.05)
    return PPG_DC_CONTACT + breathing + drift


def ppg_normal(
    duration_s: float = 30.0, bpm: float = 72.0, fs: float = PPG_FS, seed: int = 0, t0: float = 0.0
) -> Signal:
    n = _check(duration_s, fs, 10.0)
    if not 20.0 <= bpm <= 250.0:
        raise ValueError(f"bpm must be 20..250, got {bpm}")
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    ac = -PPG_AC_AMPLITUDE * _pulse_wave(rng, t, bpm)  # more blood absorbs more red light
    return Signal("ppg", fs, t0, {"red": _ppg(t, _contact_dc(rng, t, fs), ac, rng, 0.12)})


def ppg_tachycardia(
    duration_s: float = 30.0, bpm: float = 190.0, fs: float = PPG_FS, seed: int = 0, t0=0.0
) -> Signal:
    return ppg_normal(duration_s, bpm=bpm, fs=fs, seed=seed, t0=t0)


def ppg_pulse_loss(
    duration_s: float = 40.0,
    loss_at_s: float = 15.0,
    bpm: float = 72.0,
    fs: float = PPG_FS,
    seed: int = 0,
    t0: float = 0.0,
) -> Signal:
    """Finger stays on the lens, the pulsatile component fades out over 2 s."""
    n = _check(duration_s, fs, 10.0)
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    envelope = np.clip(1.0 - (t - loss_at_s) / 2.0, 0.0, 1.0)
    ac = -PPG_AC_AMPLITUDE * envelope * _pulse_wave(rng, t, bpm)
    dc = _contact_dc(rng, t, fs) + np.where(t > loss_at_s, 1.5, 0.0)  # slight perfusion shift
    return Signal("ppg", fs, t0, {"red": _ppg(t, dc, ac, rng, 0.12)})


def _cabin_scene(rng, t: np.ndarray, fs: float, level: float, flicker: float) -> np.ndarray:
    wander = 6.0 * _lowpass_noise(rng, len(t), fs, 0.3)
    return level + wander + flicker * rng.standard_normal(len(t))


def ppg_finger_off(
    duration_s: float = 30.0,
    level: float = 45.0,
    flicker: float = 1.5,
    fs: float = PPG_FS,
    seed: int = 0,
    t0: float = 0.0,
) -> Signal:
    """No finger: the camera sees the cabin, possibly a static bright surface (high level)."""
    n = _check(duration_s, fs, 10.0)
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    scene = _cabin_scene(rng, t, fs, level, flicker) if flicker > 0 else np.full(n, level)
    if flicker == 0:
        scene = scene + 0.1 * rng.standard_normal(n)
    return Signal("ppg", fs, t0, {"red": np.clip(scene, 0.0, 255.0)})


def ppg_finger_lifted(
    duration_s: float = 40.0,
    lift_at_s: float = 15.0,
    fs: float = PPG_FS,
    seed: int = 0,
    t0: float = 0.0,
) -> Signal:
    """Normal pulse, then the driver lifts the finger off the lens."""
    on = ppg_normal(duration_s, fs=fs, seed=seed, t0=t0).channels["red"]
    off = ppg_finger_off(duration_s, level=60.0, fs=fs, seed=seed + 1, t0=t0).channels["red"]
    t = np.arange(len(on)) / fs
    return Signal("ppg", fs, t0, {"red": np.where(t < lift_at_s, on, off)})


def ppg_motion_artifact(
    duration_s: float = 30.0, fs: float = PPG_FS, seed: int = 0, t0: float = 0.0
) -> Signal:
    """Finger on the lens but pressing and sliding: large irregular in-band artefacts."""
    base = ppg_normal(duration_s, fs=fs, seed=seed, t0=t0).channels["red"]
    rng = np.random.default_rng(seed + 7)
    artefact = 12.0 * _bandpass_noise(rng, len(base), fs, 0.5, 5.0)
    return Signal("ppg", fs, t0, {"red": np.clip(base + artefact, 0.0, 255.0)})


# ---------------------------------------------------------------- IMU


def _lane_keeping(rng, n: int, fs: float) -> np.ndarray:
    """Small continuous corrections, about +-8 degrees, below 0.5 Hz."""
    return np.deg2rad(8.0) * _lowpass_noise(rng, n, fs, 0.4)


def _turns(rng, t: np.ndarray) -> np.ndarray:
    """Occasional turns of 45..120 degrees that go out and come back to centre."""
    theta = np.zeros_like(t)
    start = rng.uniform(2.0, 6.0)
    while start < t[-1]:
        length = rng.uniform(2.0, 4.0)
        peak = np.deg2rad(rng.uniform(45.0, 120.0)) * rng.choice([-1.0, 1.0])
        inside = (t >= start) & (t < start + length)
        theta[inside] += peak * 0.5 * (1 - np.cos(2 * np.pi * (t[inside] - start) / length))
        start += length + rng.uniform(4.0, 10.0)
    return theta


def _imu_from_wheel(rng, t: np.ndarray, fs: float, theta: np.ndarray, road: float = 1.0):
    n = len(t)
    ax = G * np.cos(WHEEL_TILT_RAD) * np.sin(theta)
    ay = G * np.cos(WHEEL_TILT_RAD) * np.cos(theta)
    az = np.full(n, G * np.sin(WHEEL_TILT_RAD))
    vehicle = 0.5 * _lowpass_noise(rng, n, fs, 0.3)  # braking, cornering
    hi = min(25.0, 0.45 * fs)
    channels = {
        "ax": ax + vehicle + road * 0.15 * rng.standard_normal(n),
        "ay": ay + road * 0.15 * rng.standard_normal(n),
        "az": az
        + road * 0.4 * _bandpass_noise(rng, n, fs, 8.0, hi)
        + road * 0.15 * rng.standard_normal(n),
        "gx": 0.01 * rng.standard_normal(n),
        "gy": 0.01 * rng.standard_normal(n),
        "gz": np.gradient(theta, 1.0 / fs) + 0.01 * rng.standard_normal(n),
    }
    return channels


def _imu_signal(channels: dict, fs: float, t0: float) -> Signal:
    return Signal("imu", fs, t0, channels)


def imu_steering(
    duration_s: float = 30.0,
    fs: float = IMU_FS,
    seed: int = 0,
    t0: float = 0.0,
    road: float = 1.0,
) -> Signal:
    """Ordinary driving: lane keeping, turns out and back, road vibration (scaled by road)."""
    n = _check(duration_s, fs, 20.0)
    if not 0.0 <= road <= 20.0:
        raise ValueError(f"road roughness must be 0..20, got {road}")
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    theta = _lane_keeping(rng, n, fs) + _turns(rng, t)
    return _imu_signal(_imu_from_wheel(rng, t, fs, theta, road), fs, t0)


def imu_parked(
    duration_s: float = 30.0, fs: float = IMU_FS, seed: int = 0, t0: float = 0.0
) -> Signal:
    """Stopped with the engine idling: wheel still and centred, light vibration."""
    n = _check(duration_s, fs, 20.0)
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    return _imu_signal(_imu_from_wheel(rng, t, fs, np.zeros(n), road=0.3), fs, t0)


def imu_rhythmic(
    duration_s: float = 30.0,
    shake_hz: float = 5.0,
    onset_s: float = 5.0,
    amplitude: float = 2.0,
    fs: float = IMU_FS,
    seed: int = 0,
    t0: float = 0.0,
) -> Signal:
    """Steering, then sustained rhythmic shaking transmitted through the hands to the wheel."""
    n = _check(duration_s, fs, 20.0)
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    theta = _lane_keeping(rng, n, fs)
    ch = _imu_from_wheel(rng, t, fs, theta)
    jitter = 0.3 * _lowpass_noise(rng, n, fs, 0.2)
    phase = 2 * np.pi * np.cumsum(shake_hz + jitter) / fs
    on = (t >= onset_s).astype(float)
    ch["ax"] = ch["ax"] + on * amplitude * np.sin(phase)
    ch["ay"] = ch["ay"] + on * 0.5 * amplitude * np.sin(phase + 0.7)
    ch["gz"] = ch["gz"] + on * 0.3 * np.cos(phase)
    return _imu_signal(ch, fs, t0)


def imu_collapse(
    duration_s: float = 30.0,
    collapse_at_s: float = 10.0,
    tilt_deg: float = 70.0,
    fs: float = IMU_FS,
    seed: int = 0,
    t0: float = 0.0,
) -> Signal:
    """Steering, then the driver slumps onto the wheel: fast turn, impact, then no hands."""
    n = _check(duration_s, fs, 20.0)
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    theta = _lane_keeping(rng, n, fs)
    i0 = int(collapse_at_s * fs)
    held = theta[min(i0, n - 1)]
    sign = rng.choice([-1.0, 1.0])
    ramp = np.clip((t - collapse_at_s) / 0.4, 0.0, 1.0)
    theta = np.where(t < collapse_at_s, theta, held + sign * np.deg2rad(tilt_deg) * ramp)
    ch = _imu_from_wheel(rng, t, fs, theta)
    impact = (t >= collapse_at_s + 0.3) & (t < collapse_at_s + 0.4)
    ch["az"] = ch["az"] + np.where(impact, 4.0, 0.0)
    return _imu_signal(ch, fs, t0)


# ---------------------------------------------------------------- batching


def to_batches(
    sig: Signal, batch_s: float = 0.5, drop: tuple[float, float] | None = None
) -> list[SampleBatch]:
    """Cut a signal into SampleBatch objects, optionally dropping a span (seconds from t0)."""
    if not np.isfinite(batch_s) or batch_s <= 0:
        raise ValueError(f"batch length must be positive, got {batch_s}")
    per = max(1, min(MAX_BATCH_SAMPLES, round(batch_s * sig.fs)))
    batches = []
    for start in range(0, sig.n, per):
        rel = start / sig.fs
        if drop is not None and drop[0] <= rel < drop[1]:
            continue
        chunk = {
            k: tuple(float(v) for v in arr[start : start + per]) for k, arr in sig.channels.items()
        }
        batches.append(SampleBatch(kind=sig.kind, fs=sig.fs, t=sig.t0 + rel, channels=chunk))
    return batches
