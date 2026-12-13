"""Demo mode: synthetic raw signals for every sensor that has no hardware attached.

Unlike `--scenario` (which replays evidence scores), the demo feeds raw samples through the
real processing: the pulse wave goes through PpgProcessor and both trained pulse models, the
wheel motion through MotionProcessor, a simulated face through FaceTracker, and a simulated
chest-strap ECG through the trained beat model. The fusion, the state machine, the vehicle and
the emergency call then run exactly as with real sensors.

Stories (the event starts at `event_at_s`):
  normal   ordinary driving for the whole run
  cardiac  frequent ventricular extra beats 15 s before; then the pulse fades, the ECG goes
           flat, the driver slumps on the wheel, eyes close and the head drops (class C1)
  seizure  rhythmic shaking through the wheel, fast heart rate, eyes closed (class C2)

Every reading the demo produces is labelled "simulated". The signal models are not fitted to
patients (see synth.py and ecg.py): the demo shows the pipeline, not clinical performance.
"""

import asyncio
import logging
import time
from collections.abc import Callable

import numpy as np

from salus.protocol.interfaces import EvidenceSink, SampleBatch
from salus.sensors import ecg, synth
from salus.sensors.adapters import PhoneSignals
from salus.sensors.face import FaceObservation, FaceTracker
from salus.sensors.readings import Readings

log = logging.getLogger(__name__)

STORIES = ("normal", "cardiac", "seizure")
LABEL = "simulated"
LENGTH_S = 1800.0  # half an hour of signal; the demo then goes quiet (sensors stale)
STEP_S = 0.1
FACE_EMIT_S = 0.5
PVC_LEAD_S = 15.0


class DemoFeeder:
    """SensorAdapter that streams one story into the given pipelines."""

    name = "demo"

    def __init__(self, story: str, phone: PhoneSignals | None, readings: Readings,
                 *, face: bool = True, ecg_model: ecg.BeatModel | None = None,
                 event_at_s: float = 40.0, clock: Callable[[], float] = time.monotonic,
                 seed: int = 7) -> None:
        if story not in STORIES:
            raise ValueError(f"story must be one of {', '.join(STORIES)}")
        if not 5.0 <= event_at_s <= LENGTH_S - 60.0:
            raise ValueError("event_at_s must leave time before and after the event")
        self.story = story
        self._phone = phone
        self._readings = readings
        self._face = FaceTracker(source="demo-face") if face else None
        self._ecg = ecg.EcgMonitor(ecg_model) if ecg_model is not None else None
        self.event_at_s = event_at_s if story != "normal" else LENGTH_S
        self._clock = clock
        self._seed = seed

    # ------------------------------------------------------------------ signals

    def _phone_batches(self, t0: float) -> list[SampleBatch]:
        e, s, n = self.event_at_s, self._seed, LENGTH_S
        if self.story == "cardiac":
            ppg = synth.ppg_pulse_loss(n, loss_at_s=e, bpm=78.0, seed=s, t0=t0)
            imu = synth.imu_collapse(n, collapse_at_s=e + 1.5, seed=s, t0=t0)
        elif self.story == "seizure":
            ppg = self._joined(synth.ppg_normal(e, bpm=78.0, seed=s, t0=t0),
                               synth.ppg_tachycardia(n - e, bpm=140.0, seed=s + 1, t0=t0 + e))
            imu = synth.imu_rhythmic(n, onset_s=e, seed=s, t0=t0)
        else:
            ppg = synth.ppg_normal(n, bpm=72.0, seed=s, t0=t0)
            imu = synth.imu_steering(n, seed=s, t0=t0)
        batches = synth.to_batches(ppg) + synth.to_batches(imu)
        return sorted(batches, key=lambda b: b.t)

    @staticmethod
    def _joined(a: synth.Signal, b: synth.Signal) -> synth.Signal:
        """b after a, with b's level shifted to continue a's (no step at the join)."""
        ch = {k: np.concatenate([a.channels[k], b.channels[k] - b.channels[k][0]
                                 + a.channels[k][-1]]) for k in a.channels}
        return synth.Signal(a.kind, a.fs, a.t0, ch)

    def _ecg_segment(self) -> ecg.EcgSegment:
        rng = np.random.default_rng(self._seed)
        e, rr, pvc, t = self.event_at_s, [], [], 0.0
        while t < LENGTH_S - 2.0:
            if self.story == "cardiac" and t >= e:
                break  # arrest: no more beats, the strap shows a flat noisy line
            base = 60.0 / (130.0 if self.story == "seizure" and t >= e else 78.0)
            if self.story == "cardiac" and t >= e - PVC_LEAD_S and len(pvc) % 3 == 1:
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

    def prepare(self, start: float) -> None:
        """Build the whole story's signals (a few seconds of CPU; run it off the event loop)."""
        self._start = start
        self._batches = self._phone_batches(start) if self._phone is not None else []
        self._sent = 0
        self._next_face = start
        if self._ecg is not None:
            self._ecg.push(self._ecg_segment(), start)

    def tick(self, now: float, sink: EvidenceSink) -> bool:
        """Deliver everything due by `now`. False once the story is over."""
        elapsed = now - self._start
        if elapsed > LENGTH_S:
            return False
        while self._sent < len(self._batches) and self._batches[self._sent].t <= now:
            self._phone.put_samples(self._batches[self._sent])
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
        if self._ecg is not None:
            s = self._ecg.summary(now)
            self._readings.update(
                "ecg", LABEL, hr_bpm=s.hr_bpm, beats_30s=s.beats,
                ventricular_pct=None if s.ventricular_pct is None else round(s.ventricular_pct),
                counts=s.counts)
        return True

    async def run(self, sink: EvidenceSink) -> None:
        await asyncio.get_running_loop().run_in_executor(None, self.prepare, self._clock())
        log.info("demo %s: event at %.0f s", self.story, self.event_at_s)
        while self.tick(self._clock(), sink):
            await asyncio.sleep(STEP_S)
