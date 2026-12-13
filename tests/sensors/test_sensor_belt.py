"""The seat-belt sensor: breathing from belt strain (synthetic for the demo)."""

import pytest

from salus.sensors import belt


def _rate_at(signal, at_s):
    mon = belt.BreathingMonitor()
    mon.push(signal, t0=0.0)
    return mon.rate(at_s)


@pytest.mark.parametrize("bpm", [10.0, 14.0, 20.0])
def test_a_steady_breathing_rate_is_measured(bpm):
    assert _rate_at(belt.strain(60.0, rate_bpm=bpm, seed=1), 50.0) == pytest.approx(bpm, abs=1.5)


def test_breathing_that_stops_reads_zero_within_fifteen_seconds():
    signal = belt.strain(90.0, rate_bpm=14.0, stop_at_s=40.0, seed=2)
    assert _rate_at(signal, 35.0) > 10.0
    assert _rate_at(signal, 55.0) == 0.0


@pytest.mark.parametrize("seed", [3, 7, 11])
def test_fast_breathing_during_a_seizure_reads_its_rate_not_the_jerks(seed):
    signal = belt.strain(120.0, rate_bpm=14.0, fast_from_s=30.0, fast_rate_bpm=28.0, seed=seed)
    for t in (70.0, 90.0, 110.0):
        assert _rate_at(signal, t) == pytest.approx(28.0, abs=4.0)


def test_too_little_data_is_not_measured():
    assert _rate_at(belt.strain(60.0, seed=1), 5.0) is None
    assert belt.BreathingMonitor().rate(100.0) is None


def test_strain_refuses_bad_settings():
    with pytest.raises(ValueError):
        belt.strain(60.0, rate_bpm=0.0)


@pytest.mark.parametrize("seed", [2, 5, 9])
def test_ten_seconds_without_a_breath_reads_zero(seed):
    """Apnea is commonly defined as 10 s without a breath: the fade must not delay it."""
    signal = belt.strain(90.0, rate_bpm=14.0, stop_at_s=40.0, seed=seed)
    assert _rate_at(signal, 54.0) == 0.0


@pytest.mark.parametrize("seed", [1, 4])
def test_slow_steady_breathing_is_not_a_pause(seed):
    signal = belt.strain(120.0, rate_bpm=7.0, seed=seed)
    assert all(_rate_at(signal, t) > 5.0 for t in range(40, 120, 3))
