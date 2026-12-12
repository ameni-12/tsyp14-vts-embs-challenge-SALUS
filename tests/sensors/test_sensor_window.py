from cabinguard.protocol.interfaces import SampleBatch
from cabinguard.sensors.window import SampleWindow


def ppg(t, n=10, fs=10.0, **extra):
    return SampleBatch("ppg", fs, t, {"red": (1.0,) * n, **extra})


def test_contiguous_batches_accumulate_up_to_the_window():
    w = SampleWindow("ppg", ("red",), window_s=2.5)
    for k in range(5):
        assert w.push(ppg(float(k)))
    assert w.n == 25 and w.end_t == 5.0 and w.restarts == 1


def test_a_time_jump_restarts_the_window_and_records_the_gap():
    w = SampleWindow("ppg", ("red",), window_s=10.0)
    w.push(ppg(0.0))
    w.push(ppg(4.0))
    assert w.n == 10 and w.restarts == 2 and w.last_gap_s == 3.0


def test_overlapping_or_wrong_batches_are_ignored():
    w = SampleWindow("ppg", ("red",), window_s=10.0)
    w.push(ppg(0.0))
    assert not w.push(ppg(0.2))
    assert not w.push(SampleBatch("ppg", 10.0, 1.0, {"green": (1.0,)}))
    assert not w.push(SampleBatch("imu", 10.0, 1.0, {"red": (1.0,)}))
    assert w.n == 10


def test_rate_change_or_channel_set_change_restarts():
    w = SampleWindow("imu", ("ax",), window_s=10.0, optional=("gz",))
    w.push(SampleBatch("imu", 10.0, 0.0, {"ax": (0.0,) * 10, "gz": (0.0,) * 10}))
    w.push(SampleBatch("imu", 10.0, 1.0, {"ax": (0.0,) * 10}))
    assert w.restarts == 2 and set(w.data) == {"ax"}
    w.push(SampleBatch("imu", 20.0, 2.0, {"ax": (0.0,) * 20}))
    assert w.restarts == 3 and w.last_gap_s == float("inf")
