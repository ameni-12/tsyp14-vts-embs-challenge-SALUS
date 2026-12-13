"""Schema of every message the phone may send. Anything else is rejected before it is used.

The phone is untrusted input: types are strict (no strings or booleans as numbers), extra keys
are refused (so a phone cannot smuggle its own timestamp), and arrays are bounded.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from salus.protocol.interfaces import MAX_BATCH_SAMPLES, MAX_SAMPLE_RATE_HZ

MAX_TOKEN_CHARS = 128
MIN_SAMPLE_RATE_HZ = 1.0
MAX_BATCH_SPAN_S = 5.0  # the page sends about four batches a second; anything longer is not ours

Samples = Annotated[list[float], Field(min_length=1, max_length=MAX_BATCH_SAMPLES)]
Rate = Annotated[float, Field(ge=MIN_SAMPLE_RATE_HZ, le=MAX_SAMPLE_RATE_HZ)]


def _check_span(n: int, fs: float) -> None:
    if (n - 1) / fs > MAX_BATCH_SPAN_S:
        raise ValueError(f"batch spans more than {MAX_BATCH_SPAN_S} s")


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False, frozen=True)


class Hello(_Strict):
    type: Literal["hello"]
    token: Annotated[str, Field(max_length=MAX_TOKEN_CHARS)]


class Ping(_Strict):
    type: Literal["ping"]


class Ppg(_Strict):
    """Mean red level of each camera frame. Numbers only: no image ever leaves the phone."""

    type: Literal["ppg"]
    fs: Rate
    red: Samples

    @model_validator(mode="after")
    def _span(self) -> "Ppg":
        _check_span(len(self.red), self.fs)
        return self


class Imu(_Strict):
    """Acceleration in m/s^2 (gravity included), optional rotation rate in rad/s."""

    type: Literal["imu"]
    fs: Rate
    ax: Samples
    ay: Samples
    az: Samples
    gx: Samples | None = None
    gy: Samples | None = None
    gz: Samples | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "Imu":
        gyro = (self.gx, self.gy, self.gz)
        if any(g is None for g in gyro) and not all(g is None for g in gyro):
            raise ValueError("gx, gy and gz come together or not at all")
        lengths = {len(c) for c in (self.ax, self.ay, self.az, *gyro) if c is not None}
        if len(lengths) != 1:
            raise ValueError("all channels must have the same length")
        _check_span(len(self.ax), self.fs)
        return self

    def channels(self) -> dict[str, tuple[float, ...]]:
        names = ("ax", "ay", "az", "gx", "gy", "gz")
        return {n: tuple(getattr(self, n)) for n in names if getattr(self, n) is not None}


class Response(_Strict):
    """The driver tapped "I'm OK" for this challenge."""

    type: Literal["response"]
    challenge_id: Annotated[int, Field(ge=0, le=0xFFFF_FFFF)]


class VoiceResponse(_Strict):
    """The phone heard the driver say this digit, on the phone, for this challenge."""

    type: Literal["voice_response"]
    challenge_id: Annotated[int, Field(ge=0, le=0xFFFF_FFFF)]
    digit: Annotated[int, Field(ge=2, le=9)]


HELLO = TypeAdapter(Hello)
PairedMessage = Annotated[Ping | Ppg | Imu | Response | VoiceResponse, Field(discriminator="type")]
PAIRED_MESSAGE = TypeAdapter(PairedMessage)


def parse_hello(text: str) -> Hello:
    """Parse the first frame. Raises pydantic.ValidationError on anything else."""
    return HELLO.validate_json(text)


def parse(text: str) -> Ping | Ppg | Imu | Response | VoiceResponse:
    """Parse one frame after pairing. Raises pydantic.ValidationError on anything off-schema."""
    return PAIRED_MESSAGE.validate_json(text)
