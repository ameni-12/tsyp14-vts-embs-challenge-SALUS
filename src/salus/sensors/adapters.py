"""Sensor adapters: turn phone samples and webcam frames into Evidence for the DMS core.

PhoneSignals  is the SampleSink the phone page server feeds, and a SensorAdapter that emits
              CARDIAC (fingertip pulse) and MOTION (wheel) evidence about twice a second.
WheelImu      is the motion sensor on the steering wheel (used when the phone sits on the
              dashboard): a SampleSink for IMU batches and a SensorAdapter for MOTION evidence.
WebcamAdapter runs a blocking camera monitor in a worker thread and emits its evidence
              about twice a second without blocking the event loop.

No raw samples or frames leave this module; only Evidence does.
"""

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

from salus.protocol.ids import Family
from salus.protocol.interfaces import Evidence, EvidenceSink, Hint, SampleBatch
from salus.sensors.motion import MotionProcessor
from salus.sensors.ppg import PpgProcessor
from salus.sensors.readings import Readings

log = logging.getLogger(__name__)

EVIDENCE_PERIOD_S = 0.5
CAMERA_RETRY_S = 5.0
# What a camera monitor may raise; camera.py converts OpenCV errors to RuntimeError.
CAMERA_ERRORS = (OSError, RuntimeError, ValueError)


class PhoneSignals:
    """SampleSink + SensorAdapter for the phone (fingertip PPG and wheel IMU)."""

    name = "phone"

    def __init__(
        self,
        period_s: float = EVIDENCE_PERIOD_S,
        clock: Callable[[], float] = time.monotonic,
        readings: Readings | None = None,
        label: str = "phone",
    ) -> None:
        if not period_s > 0:
            raise ValueError(f"period must be positive, got {period_s}")
        self.period_s = period_s
        self._clock = clock
        self._readings = readings
        self.label = label  # "phone", or "simulated" when the demo feeds it
        self._ppg = PpgProcessor()
        self._motion = MotionProcessor()
        self._lock = threading.Lock()  # the page server may deliver from another thread

    def put_samples(self, batch: SampleBatch) -> None:
        with self._lock:
            if batch.kind == "ppg":
                self._ppg.push(batch)
            elif batch.kind == "imu":
                self._motion.push(batch)

    def evaluate(self, now: float) -> list[Evidence]:
        with self._lock:
            pulse, motion = self._ppg.evaluate(now), self._motion.evaluate(now)
            if self._readings is not None:
                self._report(pulse, motion)
            return [pulse, motion]

    def _report(self, pulse: Evidence, motion: Evidence) -> None:
        report_pulse(self._readings, self.label, self._ppg, pulse)
        report_motion(self._readings, self.label, motion)

    async def run(self, sink: EvidenceSink) -> None:
        while True:
            for evidence in self.evaluate(self._clock()):
                sink.put(evidence)
            await asyncio.sleep(self.period_s)


def report_pulse(readings: Readings, label: str, ppg: PpgProcessor, pulse: Evidence) -> None:
    """Pulse readings for the console, the assistant and the report (never for the fusion)."""
    if pulse.sqi <= 0.0:
        return
    lost = pulse.hint is Hint.PULSE_LOSS and pulse.score > 0.5
    a = ppg.last_assessment
    readings.update(
        "pulse", label,
        hr_bpm=None if lost else ppg.last_hr_bpm,
        quality="no pulse" if lost else (None if a is None else ("good" if a.good else "poor")),
        irregular_pct=None if lost or a is None or a.p_irregular is None
        else round(100.0 * a.p_irregular),
    )


def report_motion(readings: Readings, label: str, motion: Evidence) -> None:
    if motion.sqi <= 0.0:
        return
    state = {Hint.RHYTHMIC_MOTION: "shaking", Hint.COLLAPSE: "slumped"}.get(
        motion.hint, "normal") if motion.score > 0.5 else "normal"
    readings.update("motion", label, state=state)


class WheelImu:
    """The motion sensor on the steering wheel: IMU batches in, MOTION evidence out."""

    name = "wheel_imu"

    def __init__(self, period_s: float = EVIDENCE_PERIOD_S,
                 clock: Callable[[], float] = time.monotonic,
                 readings: Readings | None = None, label: str = "board") -> None:
        if not period_s > 0:
            raise ValueError(f"period must be positive, got {period_s}")
        self.period_s = period_s
        self._clock = clock
        self._readings = readings
        self.label = label
        self._motion = MotionProcessor(self.name)
        self._lock = threading.Lock()

    def put_samples(self, batch: SampleBatch) -> None:
        if batch.kind != "imu":
            raise ValueError("the wheel sensor takes IMU batches only")
        with self._lock:
            self._motion.push(batch)

    def evaluate(self, now: float) -> Evidence:
        with self._lock:
            motion = self._motion.evaluate(now)
        if self._readings is not None:
            report_motion(self._readings, self.label, motion)
        return motion

    async def run(self, sink: EvidenceSink) -> None:
        while True:
            sink.put(self.evaluate(self._clock()))
            await asyncio.sleep(self.period_s)


class CameraMonitor(Protocol):
    """Blocking per-frame analysis: read one frame, update state, return current Evidence."""

    def step(self, now: float) -> Evidence: ...

    def close(self) -> None: ...


def _default_factory() -> CameraMonitor:
    from salus.sensors.camera import open_monitor  # imports OpenCV only when used

    return open_monitor()


class WebcamAdapter:
    """SensorAdapter for the driver-facing webcam."""

    name = "webcam"

    def __init__(
        self,
        factory: Callable[[], CameraMonitor] = _default_factory,
        period_s: float = EVIDENCE_PERIOD_S,
        retry_s: float = CAMERA_RETRY_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not period_s > 0 or not retry_s > 0:
            raise ValueError("period and retry must be positive")
        self._factory = factory
        self.period_s = period_s
        self.retry_s = retry_s
        self._clock = clock

    def _no_signal(self) -> Evidence:
        return Evidence(Family.RESPONSIVENESS, self.name, self._clock(), 0.0, 0.0)

    async def run(self, sink: EvidenceSink) -> None:
        loop = asyncio.get_running_loop()
        # One worker thread: frames are read in order and close() runs after the last read.
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="webcam")
        monitor: CameraMonitor | None = None
        retry_at = 0.0
        next_emit = loop.time()
        try:
            while True:
                if monitor is None and loop.time() >= retry_at:
                    try:
                        monitor = await loop.run_in_executor(pool, self._factory)
                    except CAMERA_ERRORS as exc:  # no camera: report no signal, retry later
                        log.warning("webcam unavailable: %s", exc)
                        retry_at = loop.time() + self.retry_s
                if monitor is None:
                    sink.put(self._no_signal())
                    await asyncio.sleep(self.period_s)
                    continue
                try:
                    evidence = await loop.run_in_executor(pool, monitor.step, self._clock())
                except CAMERA_ERRORS as exc:
                    log.warning("webcam failed: %s", exc)
                    pool.submit(monitor.close)
                    monitor = None
                    retry_at = loop.time() + self.retry_s
                    continue
                if loop.time() >= next_emit:
                    sink.put(evidence)
                    next_emit = loop.time() + self.period_s
                await asyncio.sleep(0)
        finally:
            if monitor is not None:
                pool.submit(monitor.close)
            pool.shutdown(wait=False)
