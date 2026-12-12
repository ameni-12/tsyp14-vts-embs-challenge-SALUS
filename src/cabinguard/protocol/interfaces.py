"""In-process contracts between the DMS core, the sensor adapters and the driver interface.

Sensor adapters turn raw signals into Evidence. The DMS core never sees raw samples or frames.
"""

import math
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from cabinguard.protocol.ids import EventClass, Family, SystemState


class Hint(Enum):
    """What kind of sign this evidence is. Used by Layer B (why), not by Layer A (whether)."""

    NONE = "none"
    PULSE_LOSS = "pulse_loss"
    RHYTHMIC_MOTION = "rhythmic_motion"
    COLLAPSE = "collapse"
    NO_RESPONSE = "no_response"
    RESPONDED = "responded"
    NO_DRIVER_INPUT = "no_driver_input"


@dataclass(frozen=True)
class Evidence:
    """One reading from one source.

    score  0..1, how strongly this source suggests incapacitation right now
    sqi    0..1, how much the source can be trusted; 0 means "no signal", never "emergency"
    t      seconds on the DMS monotonic clock
    """

    family: Family
    source: str
    t: float
    score: float
    sqi: float
    hint: Hint = Hint.NONE

    def __post_init__(self) -> None:
        if not 0.0 <= self.score <= 1.0:
            raise ValueError(f"score must be 0..1, got {self.score}")
        if not 0.0 <= self.sqi <= 1.0:
            raise ValueError(f"sqi must be 0..1, got {self.sqi}")


SAMPLE_KINDS = frozenset({"ppg", "imu"})
MAX_BATCH_SAMPLES = 512
MAX_SAMPLE_RATE_HZ = 1000.0


@dataclass(frozen=True)
class SampleBatch:
    """Raw samples from the phone, already validated by the server that received them.

    kind      "ppg" (channel "red": mean red level per camera frame) or
              "imu" (channels "ax" "ay" "az" in m/s^2, optionally "gx" "gy" "gz" in rad/s)
    fs        sample rate in Hz
    t         DMS monotonic time of the first sample, in seconds
    """

    kind: str
    fs: float
    t: float
    channels: dict[str, tuple[float, ...]]

    def __post_init__(self) -> None:
        if self.kind not in SAMPLE_KINDS:
            raise ValueError(f"unknown sample kind: {self.kind!r}")
        if not 0.0 < self.fs <= MAX_SAMPLE_RATE_HZ:
            raise ValueError(f"implausible sample rate: {self.fs}")
        lengths = {len(values) for values in self.channels.values()}
        if len(lengths) != 1:
            raise ValueError("channels must be non-empty and of equal length")
        if not 0 < self.n <= MAX_BATCH_SAMPLES:
            raise ValueError(f"batch must hold 1..{MAX_BATCH_SAMPLES} samples")
        if not all(math.isfinite(v) for values in self.channels.values() for v in values):
            raise ValueError("samples must be finite numbers")

    @property
    def n(self) -> int:
        return len(next(iter(self.channels.values())))


class SampleSink(Protocol):
    def put_samples(self, batch: SampleBatch) -> None: ...


class EvidenceSink(Protocol):
    def put(self, evidence: Evidence) -> None: ...


class SensorAdapter(Protocol):
    """A webcam, phone, wheel board or watch. Runs until cancelled, pushing Evidence."""

    name: str

    async def run(self, sink: EvidenceSink) -> None: ...


@dataclass(frozen=True)
class HmiEvent:
    """What the driver interface should show. first_aid is set only once the car has stopped."""

    state: SystemState
    challenge_id: int | None = None
    first_aid: EventClass | None = None
    lost_sensor: str | None = None


class HmiSink(Protocol):
    async def publish(self, event: HmiEvent) -> None: ...
