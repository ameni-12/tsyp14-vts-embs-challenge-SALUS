"""Scripted scenarios: the JSON format, its validation, and the adapter that replays it."""

import asyncio

import pytest

from cabinguard.dms.scenario import (
    ScriptedAdapter,
    load_scenario,
    parse_scenario,
    scenario_names,
)
from cabinguard.protocol.ids import TICK_S, Family
from cabinguard.protocol.interfaces import Evidence, Hint

NAMES = ["cardiac", "false_alarm_recovered", "normal", "seizure", "sensor_loss"]


def raw(**overrides) -> dict:
    track = {"family": "CARDIAC", "source": "ppg", "keyframes": [
        {"at": 0.0, "score": 0.1, "sqi": 0.9},
        {"at": 2.0, "score": 0.9, "sqi": 0.8, "hint": "pulse_loss"},
        {"at": 4.0, "absent": True},
    ]}
    return {"description": "test", "tracks": [track]} | overrides


def test_the_five_scenarios_are_shipped():
    assert scenario_names() == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_every_shipped_scenario_loads_and_describes_itself(name):
    scenario = load_scenario(name)
    assert scenario.name == name
    assert scenario.description
    assert scenario.evidence(0.0, now=5.0)


@pytest.mark.parametrize("name", ["nope", "../cardiac", "cardiac.json", ""])
def test_unknown_scenario_names_are_refused(name):
    with pytest.raises(ValueError, match="cardiac"):
        load_scenario(name)


def test_a_keyframe_holds_until_the_next_one():
    scenario = parse_scenario("t", raw())
    assert scenario.evidence(0.0, now=50.0) == [Evidence(Family.CARDIAC, "ppg", 50.0, 0.1, 0.9)]
    assert scenario.evidence(1.99, now=51.0)[0].score == 0.1
    assert scenario.evidence(2.0, now=52.0) == [
        Evidence(Family.CARDIAC, "ppg", 52.0, 0.9, 0.8, Hint.PULSE_LOSS)]


def test_an_absent_keyframe_silences_the_source():
    assert parse_scenario("t", raw()).evidence(4.0, now=1.0) == []


def test_the_last_keyframe_holds_for_ever():
    data = raw()
    data["tracks"][0]["keyframes"].pop()
    assert parse_scenario("t", data).evidence(3600.0, now=1.0)[0].score == 0.9


def test_a_source_is_silent_before_its_first_keyframe():
    data = raw()
    data["tracks"][0]["keyframes"].pop(0)
    assert parse_scenario("t", data).evidence(1.0, now=1.0) == []


def bad(path: str, value) -> dict:
    """A valid scenario with one field replaced: "top.x", "track.x" or "key0.x"."""
    data = raw()
    track = data["tracks"][0]
    where, key = path.split(".")
    {"top": data, "track": track, "key0": track["keyframes"][0]}[where][key] = value
    return data


@pytest.mark.parametrize("data", [
    bad("track.family", "LIVER"),
    bad("track.family", ["CARDIAC"]),
    bad("key0.hint", ["none"]),
    bad("track.source", ""),
    bad("track.source", "x" * 65),
    bad("track.keyframes", []),
    bad("track.extra", 1),
    bad("key0.score", 1.5),
    bad("key0.score", "high"),
    bad("key0.sqi", -0.1),
    bad("key0.hint", "fainted"),
    bad("key0.at", -1.0),
    bad("key0.at", 3.0),  # not ascending
    bad("key0.at", float("nan")),
    bad("key0.surprise", 1),
    bad("top.tracks", []),
    bad("top.description", 5),
    bad("top.extra", 1),
    raw(tracks=raw()["tracks"] * 2),  # the same source twice
    [],
])
def test_malformed_scenarios_are_refused(data):
    with pytest.raises(ValueError):
        parse_scenario("t", data)


def test_absent_keyframe_must_not_carry_values():
    data = raw()
    data["tracks"][0]["keyframes"][2]["score"] = 0.5
    with pytest.raises(ValueError):
        parse_scenario("t", data)


class Sink:
    def __init__(self) -> None:
        self.items: list[Evidence] = []

    def put(self, evidence: Evidence) -> None:
        self.items.append(evidence)


async def test_adapter_replays_the_script_on_the_tick_until_cancelled():
    now = 100.0

    async def sleep(delay: float) -> None:
        nonlocal now
        now += delay
        if now > 105.0:
            raise asyncio.CancelledError

    adapter = ScriptedAdapter(parse_scenario("t", raw()), clock=lambda: now, sleep=sleep)
    sink = Sink()
    with pytest.raises(asyncio.CancelledError):
        await adapter.run(sink)
    assert adapter.name == "scenario:t"
    assert [e.t for e in sink.items] == [100.0 + i * TICK_S for i in range(8)]
    assert [e.score for e in sink.items] == [0.1] * 4 + [0.9] * 4
