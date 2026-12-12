import asyncio
import threading
import time

import pytest

from cabinguard.protocol.ids import Family
from cabinguard.protocol.interfaces import Evidence, EvidenceSink, Hint, SampleSink, SensorAdapter
from cabinguard.sensors import synth
from cabinguard.sensors.adapters import PhoneSignals, WebcamAdapter


class ListSink:
    def __init__(self) -> None:
        self.items: list[Evidence] = []

    def put(self, evidence: Evidence) -> None:
        self.items.append(evidence)


def feed(phone, *sigs):
    for sig in sigs:
        for b in synth.to_batches(sig):
            phone.put_samples(b)


def test_phone_signals_meets_both_protocols():
    phone = PhoneSignals()
    as_sink: SampleSink = phone
    as_adapter: SensorAdapter = phone
    assert phone.name == "phone"
    assert callable(as_sink.put_samples) and asyncio.iscoroutinefunction(as_adapter.run)
    sink: EvidenceSink = ListSink()
    assert callable(sink.put)


def test_phone_routes_ppg_to_cardiac_and_imu_to_motion():
    phone = PhoneSignals()
    feed(phone, synth.ppg_normal(duration_s=20.0, t0=100.0), synth.imu_steering(20.0, t0=100.0))
    out = {e.family: e for e in phone.evaluate(120.0)}
    assert set(out) == {Family.CARDIAC, Family.MOTION}
    assert out[Family.CARDIAC].sqi > 0.6 and out[Family.MOTION].sqi > 0.6
    assert all(e.t == 120.0 and e.score < 0.1 for e in out.values())


def test_phone_reports_pulse_loss_and_collapse():
    phone = PhoneSignals()
    ppg = synth.to_batches(synth.ppg_pulse_loss(duration_s=30.0))
    imu = synth.to_batches(synth.imu_collapse(duration_s=30.0))
    for p, m in zip(ppg, imu, strict=True):  # live interleaving, evaluated twice a second
        phone.put_samples(p)
        phone.put_samples(m)
        out = {e.family: e for e in phone.evaluate(p.t + 0.5)}
    assert out[Family.CARDIAC].hint is Hint.PULSE_LOSS and out[Family.CARDIAC].score > 0.8
    assert out[Family.MOTION].hint is Hint.COLLAPSE and out[Family.MOTION].score > 0.8


def test_phone_with_no_data_reports_no_signal():
    out = PhoneSignals().evaluate(5.0)
    assert len(out) == 2 and all(e.sqi == 0.0 and e.score == 0.0 for e in out)


async def test_phone_run_emits_about_twice_a_second_until_cancelled():
    clock = iter(range(10_000))
    phone = PhoneSignals(period_s=0.02, clock=lambda: float(next(clock)))
    sink = ListSink()
    task = asyncio.create_task(phone.run(sink))
    await asyncio.sleep(0.11)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert 6 <= len(sink.items) <= 14
    assert {e.family for e in sink.items} == {Family.CARDIAC, Family.MOTION}


def test_phone_default_period_is_half_a_second():
    assert PhoneSignals().period_s == 0.5


def test_put_samples_is_safe_from_another_thread():
    phone = PhoneSignals()
    sig = synth.ppg_normal(duration_s=20.0)
    th = threading.Thread(target=feed, args=(phone, sig))
    th.start()
    for _ in range(50):
        phone.evaluate(10.0)
    th.join()
    assert phone.evaluate(20.0)[0].sqi > 0.6


class FakeMonitor:
    def __init__(self, delay: float = 0.03) -> None:
        self.delay = delay
        self.closed = False
        self.steps = 0

    def step(self, now: float) -> Evidence:
        time.sleep(self.delay)  # a blocking camera read
        self.steps += 1
        return Evidence(Family.RESPONSIVENESS, "webcam", now, 0.0, 0.9)

    def close(self) -> None:
        self.closed = True


async def test_webcam_blocking_reads_do_not_block_the_event_loop():
    monitor = FakeMonitor(delay=0.05)
    cam = WebcamAdapter(factory=lambda: monitor, period_s=0.1)
    sink = ListSink()
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.005)
            ticks += 1

    tick_task = asyncio.create_task(ticker())
    task = asyncio.create_task(cam.run(sink))
    await asyncio.sleep(0.5)
    task.cancel()
    tick_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)  # let the worker thread finish its frame and close
    assert ticks > 40
    assert monitor.steps >= 5
    assert 3 <= len(sink.items) <= 7
    assert all(e.family is Family.RESPONSIVENESS for e in sink.items)
    assert monitor.closed


async def test_webcam_that_cannot_open_reports_no_signal():
    def broken():
        raise RuntimeError("no camera")

    cam = WebcamAdapter(factory=broken, period_s=0.02, retry_s=10.0)
    sink = ListSink()
    task = asyncio.create_task(cam.run(sink))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sink.items and all(e.sqi == 0.0 and e.score == 0.0 for e in sink.items)
    assert cam.name == "webcam"


async def test_webcam_that_fails_mid_run_reports_no_signal_and_closes():
    class Failing(FakeMonitor):
        def step(self, now: float) -> Evidence:
            raise OSError("camera unplugged")

    monitor = Failing()
    cam = WebcamAdapter(factory=lambda: monitor, period_s=0.02, retry_s=10.0)
    sink = ListSink()
    task = asyncio.create_task(cam.run(sink))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert monitor.closed
    assert sink.items and all(e.sqi == 0.0 for e in sink.items)
