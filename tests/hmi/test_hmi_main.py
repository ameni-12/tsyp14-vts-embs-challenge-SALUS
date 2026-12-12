"""Standalone runner: origins, printing sinks and the demo sequence."""

import asyncio

from cabinguard.hmi.__main__ import PrintingSinks, demo_events, origins_for
from cabinguard.protocol.ids import EventClass, Family, SystemState
from cabinguard.protocol.interfaces import Evidence, Hint, SampleBatch


def test_origins_cover_lan_and_localhost():
    assert origins_for(["192.168.1.20"], 8443) == {
        "https://192.168.1.20:8443",
        "https://127.0.0.1:8443",
        "https://localhost:8443",
    }


def test_printing_sinks_print_numbers_only(capsys):
    sinks = PrintingSinks()
    sinks.put_samples(SampleBatch("ppg", 30.0, 1.0, {"red": (1.0, 2.0)}))
    sinks.put(Evidence(Family.RESPONSIVENESS, "phone-button", 2.0, 0.0, 1.0, Hint.RESPONDED))
    out = capsys.readouterr().out
    assert "ppg" in out and "n=2" in out
    assert "phone-button" in out


def test_demo_walks_every_alert_state_and_ends_with_first_aid():
    events = list(demo_events())
    states = [e.state for e in events]
    for state in (SystemState.ALERT, SystemState.VERIFICATION, SystemState.DECELERATING,
                  SystemState.STOPPED, SystemState.DEGRADED):
        assert state in states
    assert {e.first_aid for e in events if e.state is SystemState.STOPPED} == {
        EventClass.C1_CARDIAC, EventClass.C2_SEIZURE, EventClass.C3_UNCERTAIN
    }
    assert all(e.challenge_id is not None for e in events if e.state is SystemState.ALERT)


def test_main_module_imports_without_running():
    assert asyncio.iscoroutinefunction(__import__("cabinguard.hmi.__main__", fromlist=["serve"]).serve)
