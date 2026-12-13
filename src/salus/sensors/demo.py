"""Demo mode: synthetic signals sent the way each piece of hardware would send them.

In the car the phone sits on the dashboard: it is the driver's screen and voice, and its own
camera and motion samples are not used. The signals come from four pieces of (virtual) hardware:

  grip pulse board   ESP32 + MAX30102 on the wheel grip. A VirtualSensorBoard speaks the
                     firmware's serial protocol, and the real PulseBoard adapter reads it:
                     HMAC-signed batches under a fresh session nonce, sequence and lag checks.
                     -> CARDIAC evidence
  wheel motion       IMU on the steering wheel -> MotionProcessor -> MOTION evidence
  seat belt          ECG electrodes -> trained beat model -> rhythm reading
                     strain gauge   -> breathing rate reading
                     (readings for the report only: never the fusion)
  driver camera      eye and head observations -> FaceTracker -> RESPONSIVENESS evidence

Steering and pedals come from the car itself (`python -m salus.vehicle`), as in a real run.

Stories (the event starts at `event_at_s`, or live: `trigger`/`retell` switch the story while
the demo runs, with the event starting TRIGGER_LEAD_S later; see salus.console):
  normal   ordinary driving for the whole run
  cardiac  frequent ventricular extra beats 15 s before; then the pulse fades, the ECG goes
           flat, breathing fades out over a few seconds, the driver slumps on the wheel, eyes close (class C1)
  seizure  rhythmic shaking through the wheel, fast heart rate, fast shallow breathing,
           eyes closed (class C2)

Every reading the demo produces is labelled "simulated". The signal models are not fitted to
patients (see synth.py, ecg.py, belt.py): the demo shows the pipeline, not clinical performance.
"""

import asyncio
import bisect
import errno
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from salus.boards.link import SENSOR_KEY_LEN, PortError
from salus.boards.virtual import RATE_CHZ, VirtualSensorBoard
from salus.protocol.interfaces import EvidenceSink, SampleBatch
from salus.sensors import belt, ecg, synth
from salus.sensors.adapters import WheelImu
from salus.sensors.face import FaceObservation, FaceTracker
from salus.sensors.pulse_board import PulseBoard
from salus.sensors.readings import Readings

log = logging.getLogger(__name__)

STORIES = ("normal", "cardiac", "seizure")
LABEL = "simulated"
LENGTH_S = 1800.0  # half an hour of signal; the demo then goes quiet (sensors stale)
STEP_S = 0.1
FACE_EMIT_S = 0.5
PVC_LEAD_S = 15.0
TRIGGER_LEAD_S = 1.0  # a live trigger: the event starts this long after the button press
CAMERA_SOURCE = "driver_camera"
BOARD_FS = RATE_CHZ / 100


@dataclass(frozen=True)
class _Plan:
    """A story's signals, built ahead so the switch itself is instant."""

    story: str
    event_at_s: float
    batches: list[SampleBatch]
    strain: np.ndarray
    ecg: ecg.EcgSegment | None
    pulse: synth.Signal


class DemoFeeder:
    """The virtual hardware of one story. `pulse_board` and `wheel` are adapters of their own
    (see `adapters()`); `run` drives the wheel, the seat belt and the camera."""

    name = "demo"

    def __init__(self, story: str, readings: Readings, *, face: bool = True,
                 ecg_model: ecg.BeatModel | None = None, event_at_s: float = 40.0,
                 clock: Callable[[], float] = time.monotonic, seed: int = 7) -> None:
        if story not in STORIES:
            raise ValueError(f"story must be one of {', '.join(STORIES)}")
        if not 5.0 <= event_at_s <= LENGTH_S - 60.0:
            raise ValueError("event_at_s must leave time before and after the event")
        self.story = story
        self._readings = readings
        self._face = FaceTracker(source=CAMERA_SOURCE) if face else None
        self._ecg = ecg.EcgMonitor(ecg_model) if ecg_model is not None else None
        self._breathing = belt.BreathingMonitor()
        self.event_at_s = event_at_s if story != "normal" else LENGTH_S
        self._clock = clock
        self._seed = seed
        key = secrets.token_bytes(SENSOR_KEY_LEN)  # this run's board key, shared in memory only
        self._key = key
        self._board: VirtualSensorBoard | None = None
        self.pulse_board = PulseBoard(self._open_board, key, clock=clock, readings=readings,
                                      label=LABEL)
        self.wheel = WheelImu(clock=clock, readings=readings, label=LABEL)

    def adapters(self) -> list:
        return [self.pulse_board, self.wheel, self]

    def _open_board(self) -> VirtualSensorBoard:
        if self._board is None:  # signals not built yet: the board is "not plugged in"
            raise PortError(errno.ENODEV, "virtual pulse board not ready")
        return self._board

    # ------------------------------------------------------------------ signals
    # Pure functions of (story, event time, start): run off the event loop.

    def _pulse_signal(self, story: str, e: float, t0: float) -> synth.Signal:
        s, n = self._seed, LENGTH_S
        if story == "cardiac":
            return synth.ppg_pulse_loss(n, loss_at_s=e, bpm=78.0, fs=BOARD_FS, seed=s, t0=t0)
        if story == "seizure":
            return self._joined(synth.ppg_normal(e, bpm=78.0, fs=BOARD_FS, seed=s, t0=t0),
                                synth.ppg_tachycardia(n - e, bpm=140.0, fs=BOARD_FS, seed=s + 1,
                                                      t0=t0 + e))
        return synth.ppg_normal(n, bpm=72.0, fs=BOARD_FS, seed=s, t0=t0)

    def _wheel_batches(self, story: str, e: float, t0: float) -> list[SampleBatch]:
        s, n = self._seed, LENGTH_S
        if story == "cardiac":
            imu = synth.imu_collapse(n, collapse_at_s=e + 1.5, seed=s, t0=t0)
        elif story == "seizure":
            imu = synth.imu_rhythmic(n, onset_s=e, seed=s, t0=t0)
        else:
            imu = synth.imu_steering(n, seed=s, t0=t0)
        return synth.to_batches(imu)

    def _belt_strain(self, story: str, e: float) -> np.ndarray:
        s, n = self._seed, LENGTH_S
        if story == "cardiac":
            return belt.strain(n, rate_bpm=14.0, stop_at_s=e, seed=s)  # arrest: breathing fades out
        if story == "seizure":
            return belt.strain(n, rate_bpm=14.0, fast_from_s=e, fast_rate_bpm=28.0, seed=s)
        return belt.strain(n, rate_bpm=14.0, seed=s)

    @staticmethod
    def _joined(a: synth.Signal, b: synth.Signal) -> synth.Signal:
        """b after a, with b's level shifted to continue a's (no step at the join)."""
        ch = {k: np.concatenate([a.channels[k], b.channels[k] - b.channels[k][0]
                                 + a.channels[k][-1]]) for k in a.channels}
        return synth.Signal(a.kind, a.fs, a.t0, ch)

    def _ecg_segment(self, story: str, e: float) -> ecg.EcgSegment:
        rng = np.random.default_rng(self._seed)
        rr, pvc, t = [], [], 0.0
        while t < LENGTH_S - 2.0:
            if story == "cardiac" and t >= e:
                break  # arrest: no more beats, the belt electrodes show a flat noisy line
            base = 60.0 / (130.0 if story == "seizure" and t >= e else 78.0)
            if story == "cardiac" and t >= e - PVC_LEAD_S and len(pvc) % 3 == 1:
                rr.append(0.6 * base)
                pvc.append(True)
            elif pvc and pvc[-1]:
                rr.append(1.4 * base)  # compensatory pause after an extra beat
                pvc.append(False)
            else:
                rr.append(base * (1.0 + 0.03 * rng.normal()))
                pvc.append(False)
            t += rr[-1]
        seg = ecg.synthesize(rr, pvc, seed=self._seed)
        n = int(LENGTH_S * ecg.FS)
        if len(seg.signal) < n:
            tail = 0.02 * rng.normal(size=n - len(seg.signal))
            seg = ecg.EcgSegment(np.concatenate([seg.signal, tail]), seg.r_index, seg.kinds)
        return seg

    def _face_obs(self, elapsed: float) -> FaceObservation:
        after = elapsed - self.event_at_s
        if self.story == "cardiac" and after >= 1.0:
            drop = min(1.0, (after - 1.0) / 1.0)
            return FaceObservation(face=True, brightness=120.0, eyes_closed=True,
                                   face_cy=0.5 + 0.6 * drop)
        if self.story == "seizure" and after >= 2.0:
            return FaceObservation(face=True, brightness=120.0, eyes_closed=True,
                                   face_cy=0.5 + 0.05 * np.sin(2 * np.pi * 5.0 * elapsed))
        blink = (elapsed % 4.0) < 0.15
        return FaceObservation(face=True, brightness=120.0, eyes_closed=blink, face_cy=0.5)

    # ------------------------------------------------------------------ run

    def _plan(self, story: str, e: float, start: float) -> _Plan:
        return _Plan(story, e, self._wheel_batches(story, e, start), self._belt_strain(story, e),
                     self._ecg_segment(story, e) if self._ecg is not None else None,
                     self._pulse_signal(story, e, start))

    def prepare(self, start: float) -> None:
        """Build the whole story's signals (a few seconds of CPU; run it off the event loop)."""
        self._start = start
        plan = self._plan(self.story, self.event_at_s, start)
        self._batches = plan.batches
        self._sent = 0
        self._next_face = start
        self._breathing.push(plan.strain, start)
        if self._ecg is not None and plan.ecg is not None:
            self._ecg.push(plan.ecg, start)
        self._board = VirtualSensorBoard(self._key, plan.pulse, clock=self._clock)

    # ------------------------------------------------------------------ live retelling

    @property
    def prepared(self) -> bool:
        return self._board is not None

    def elapsed(self, now: float) -> float | None:
        return now - self._start if self.prepared else None

    def plan_story(self, story: str, now: float) -> _Plan:
        """Signals for `story` with its event starting TRIGGER_LEAD_S after `now` ("normal":
        no event). Pure computation: safe to run in a worker thread; `apply` installs it."""
        if story not in STORIES:
            raise ValueError(f"story must be one of {', '.join(STORIES)}")
        if not self.prepared:
            raise RuntimeError("the demo has not started yet")
        e = LENGTH_S
        if story != "normal":
            e = max(0.0, now - self._start) + TRIGGER_LEAD_S
            if e > LENGTH_S - 60.0:
                raise ValueError("the demo's signals are almost over: restart it")
        return self._plan(story, e, self._start)

    def apply(self, plan: _Plan, now: float) -> None:
        """Switch to `plan` from `now` on. What was already delivered stays as it was."""
        if not self.prepared:
            raise RuntimeError("the demo has not started yet")
        last = self._batches[self._sent - 1].t if self._sent else -float("inf")
        self._batches = plan.batches
        self._sent = bisect.bisect_right([b.t for b in plan.batches], last)
        self._breathing.push(plan.strain, self._start)  # same timeline: no gap in the rate
        if self._ecg is not None and plan.ecg is not None:
            self._ecg.push(plan.ecg, self._start, since=now)
        self._board.replace_signal(plan.pulse)
        self.story, self.event_at_s = plan.story, plan.event_at_s
        if plan.story != "normal":
            log.info("demo %s: event at %.1f s (triggered live)", plan.story, plan.event_at_s)
        else:
            log.info("demo back to normal driving")

    def trigger(self, story: str, now: float | None = None) -> float:
        """Start `story`'s event now (or go back to normal driving). Returns the event time."""
        now = self._clock() if now is None else now
        self.apply(self.plan_story(story, now), now)
        return self.event_at_s

    async def retell(self, story: str) -> float:
        """`trigger` with the signal building in a worker thread."""
        loop = asyncio.get_running_loop()
        plan = await loop.run_in_executor(None, self.plan_story, story, self._clock())
        self.apply(plan, self._clock())
        return self.event_at_s

    def status(self, now: float | None = None) -> dict:
        now = self._clock() if now is None else now
        elapsed = self.elapsed(now)
        event = None if self.story == "normal" else self.event_at_s
        return {"story": self.story, "elapsed_s": None if elapsed is None else round(elapsed, 1),
                "event_at_s": event if event is None else round(event, 1),
                "since_event_s": None if event is None or elapsed is None
                else round(elapsed - event, 1)}

    def tick(self, now: float, sink: EvidenceSink) -> bool:
        """Deliver everything due by `now`. False once the story is over."""
        elapsed = now - self._start
        if elapsed > LENGTH_S:
            return False
        while self._sent < len(self._batches) and self._batches[self._sent].t <= now:
            self.wheel.put_samples(self._batches[self._sent])
            self._sent += 1
        if self._face is not None:
            obs = self._face_obs(elapsed)
            evidence = self._face.update(now, obs)
            if now >= self._next_face:
                sink.put(evidence)
                self._next_face = now + FACE_EMIT_S
                self._readings.update(
                    "eyes", LABEL, state="closed" if obs.eyes_closed else "open",
                    head="down" if (obs.face_cy or 0.5) > 0.8 else "up")
        rate = self._breathing.rate(now)
        if rate is not None:
            self._readings.update("breathing", LABEL, rate_bpm=round(rate, 1))
        if self._ecg is not None:
            s = self._ecg.summary(now)
            self._readings.update(
                "ecg", LABEL, hr_bpm=s.hr_bpm, beats_30s=s.beats,
                ventricular_pct=None if s.ventricular_pct is None else round(s.ventricular_pct),
                counts=s.counts, rhythm=s.rhythm.name)
        return True

    async def run(self, sink: EvidenceSink) -> None:
        await asyncio.get_running_loop().run_in_executor(None, self.prepare, self._clock())
        if self.story != "normal":
            log.info("demo %s: event at %.0f s", self.story, self.event_at_s)
        while self.tick(self._clock(), sink):
            await asyncio.sleep(STEP_S)
