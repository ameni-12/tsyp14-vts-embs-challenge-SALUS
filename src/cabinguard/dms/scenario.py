"""Scripted scenarios: timed evidence replayed with no sensors attached.

A scenario is a JSON file in `scenarios/`:

    {"description": "...",
     "tracks": [{"family": "CARDIAC", "source": "scenario-ppg",
                 "keyframes": [{"at": 0.0, "score": 0.05, "sqi": 0.9},
                               {"at": 4.0, "score": 0.95, "sqi": 0.9, "hint": "pulse_loss"},
                               {"at": 9.0, "absent": true}]}]}

A keyframe holds until the next one, and the last one holds for ever. `"absent": true` means
the source says nothing from then on (an unplugged sensor), so its evidence goes stale.
"""

import asyncio
import itertools
import json
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from cabinguard.protocol.ids import TICK_S, Family
from cabinguard.protocol.interfaces import Evidence, EvidenceSink, Hint

SCENARIO_DIR = Path(__file__).parent / "scenarios"
MAX_TRACKS = 16
MAX_KEYFRAMES = 256
MAX_SOURCE_CHARS = 64
_TOP_KEYS = {"description", "tracks"}
_TRACK_KEYS = {"family", "source", "keyframes"}
_KEYFRAME_KEYS = {"at", "score", "sqi", "hint"}
_ABSENT_KEYS = {"at", "absent"}


class ScenarioError(ValueError):
    """The scenario name or file is not what the format allows."""


@dataclass(frozen=True)
class Keyframe:
    at: float
    score: float = 0.0
    sqi: float = 0.0
    hint: Hint = Hint.NONE
    absent: bool = False


@dataclass(frozen=True)
class Track:
    family: Family
    source: str
    keyframes: tuple[Keyframe, ...]

    def at(self, elapsed: float) -> Keyframe | None:
        current = None
        for keyframe in self.keyframes:
            if keyframe.at > elapsed:
                break
            current = keyframe
        return None if current is None or current.absent else current


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    tracks: tuple[Track, ...]

    def evidence(self, elapsed: float, *, now: float) -> list[Evidence]:
        """What every scripted source reports `elapsed` seconds in, stamped with `now`."""
        out = []
        for track in self.tracks:
            keyframe = track.at(elapsed)
            if keyframe is not None:
                out.append(Evidence(track.family, track.source, now, keyframe.score,
                                    keyframe.sqi, keyframe.hint))
        return out


def scenario_names() -> list[str]:
    return sorted(path.stem for path in SCENARIO_DIR.glob("*.json"))


def load_scenario(name: str) -> Scenario:
    names = scenario_names()
    if name not in names:  # also keeps a name from being used as a path
        raise ScenarioError(f"unknown scenario {name!r}; available: {', '.join(names)}")
    return parse_scenario(name, json.loads((SCENARIO_DIR / f"{name}.json").read_text()))


def parse_scenario(name: str, data: object) -> Scenario:
    """Validate decoded JSON. Raises ScenarioError on anything outside the format."""
    top = _mapping(data, _TOP_KEYS, "scenario")
    description = top.get("description")
    if not isinstance(description, str):
        raise ScenarioError("scenario description must be a string")
    raw_tracks = top.get("tracks")
    if not isinstance(raw_tracks, list) or not 0 < len(raw_tracks) <= MAX_TRACKS:
        raise ScenarioError(f"scenario needs 1..{MAX_TRACKS} tracks")
    tracks = tuple(_track(raw) for raw in raw_tracks)
    if len({(t.family, t.source) for t in tracks}) != len(tracks):
        raise ScenarioError("two tracks describe the same source")
    return Scenario(name, description, tracks)


def _mapping(data: object, allowed: set[str], what: str) -> dict:
    if not isinstance(data, dict):
        raise ScenarioError(f"{what} must be an object")
    if extra := set(data) - allowed:
        raise ScenarioError(f"unknown {what} keys: {sorted(extra)}")
    return data


def _track(data: object) -> Track:
    raw = _mapping(data, _TRACK_KEYS, "track")
    try:
        family = Family[raw.get("family")]
    except (KeyError, TypeError):
        raise ScenarioError(f"unknown family: {raw.get('family')!r}") from None
    source = raw.get("source")
    if not isinstance(source, str) or not 0 < len(source) <= MAX_SOURCE_CHARS:
        raise ScenarioError(f"source must be a string of 1..{MAX_SOURCE_CHARS} characters")
    raw_keyframes = raw.get("keyframes")
    if not isinstance(raw_keyframes, list) or not 0 < len(raw_keyframes) <= MAX_KEYFRAMES:
        raise ScenarioError(f"track needs 1..{MAX_KEYFRAMES} keyframes")
    keyframes = tuple(_keyframe(k) for k in raw_keyframes)
    if any(a.at >= b.at for a, b in itertools.pairwise(keyframes)):
        raise ScenarioError("keyframe times must rise")
    return Track(family, source, keyframes)


def _keyframe(data: object) -> Keyframe:
    absent = isinstance(data, dict) and data.get("absent") is True
    raw = _mapping(data, _ABSENT_KEYS if absent else _KEYFRAME_KEYS, "keyframe")
    at = _number(raw.get("at"), "at")
    if at < 0.0:
        raise ScenarioError("keyframe time must not be negative")
    if absent:
        return Keyframe(at, absent=True)
    score, sqi = _number(raw.get("score"), "score"), _number(raw.get("sqi"), "sqi")
    if not (0.0 <= score <= 1.0 and 0.0 <= sqi <= 1.0):
        raise ScenarioError("score and sqi must be 0..1")
    try:
        hint = Hint(raw.get("hint", Hint.NONE.value))
    except ValueError:
        raise ScenarioError(f"unknown hint: {raw.get('hint')!r}") from None
    return Keyframe(at, score, sqi, hint)


def _number(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ScenarioError(f"{what} must be a finite number")
    return float(value)


class ScriptedAdapter:
    """A SensorAdapter that replays a scenario every tick until cancelled."""

    def __init__(self, scenario: Scenario, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 period_s: float = TICK_S) -> None:
        self.name = f"scenario:{scenario.name}"
        self._scenario = scenario
        self._clock = clock
        self._sleep = sleep
        self._period_s = period_s

    async def run(self, sink: EvidenceSink) -> None:
        start = self._clock()
        tick = 0
        while True:
            now = self._clock()
            for evidence in self._scenario.evidence(now - start, now=now):
                sink.put(evidence)
            tick += 1
            await self._sleep(max(0.0, start + tick * self._period_s - self._clock()))
