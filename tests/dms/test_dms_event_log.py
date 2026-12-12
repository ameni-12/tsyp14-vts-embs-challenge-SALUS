"""The event log: one JSON line per transition, with nothing medical in it."""

import json
import stat

import pytest

from cabinguard.dms.event_log import LOG_NAME, EventLog
from cabinguard.dms.fusion import fuse
from cabinguard.protocol import keys
from cabinguard.protocol.ids import Family, ReasonCode, SystemState
from cabinguard.protocol.interfaces import Evidence, Hint

S = SystemState
FORBIDDEN = ("C0_", "C1_", "C2_", "C3_", "event_class", "first_aid", "hint", "pulse_loss",
             "rhythmic", "collapse", "sample", "seizure")


def lines(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def app_log() -> list[dict]:
    return lines(keys.state_dir() / LOG_NAME)


def test_a_line_holds_time_state_scores_and_reasons(tmp_path):
    decision = fuse([Evidence(Family.CARDIAC, "ppg", 10.0, 0.9, 0.8, Hint.PULSE_LOSS),
                     Evidence(Family.MOTION, "webcam", 10.0, 0.7, 1.0, Hint.COLLAPSE)], 10.0)
    log = EventLog(tmp_path / "events.jsonl")
    log.write(t=1_797_000_000.1234, state=S.SUSPECT, decision=decision, reasons=["layer_a"])
    assert lines(tmp_path / "events.jsonl") == [{
        "t": 1_797_000_000.123,
        "state": "SUSPECT",
        "score": decision.score,
        "families": {
            "CARDIAC": {"score": 0.9, "quality": 0.8},
            "MOTION": {"score": 0.7, "quality": 1.0},
            "VEHICLE": {"score": 0.0, "quality": 0.0},
            "RESPONSIVENESS": {"score": 0.0, "quality": 0.0},
        },
        "reasons": ["layer_a"],
    }]


def test_the_log_is_private_and_appended_across_restarts(tmp_path):
    path = tmp_path / "events.jsonl"
    for state in (S.SUSPECT, S.MONITORING):
        EventLog(path).write(t=1.0, state=state, decision=fuse([], 0.0), reasons=[])
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [line["state"] for line in lines(path)] == ["SUSPECT", "MONITORING"]


def test_a_failed_write_is_counted_and_never_raised(tmp_path):
    path = tmp_path / "events.jsonl"
    log = EventLog(path)
    path.unlink()
    path.mkdir()
    log.write(t=1.0, state=S.SUSPECT, decision=fuse([], 0.0), reasons=[])
    assert log.failed == 1


def test_every_transition_of_an_event_is_logged_with_its_reason(make_rig):
    rig = make_rig("cardiac")
    rig.run_until(S.STOPPED)
    log = app_log()
    assert [(line["state"], line["reasons"]) for line in log] == [
        ("SUSPECT", ["layer_a"]),
        ("ALERT", ["persisted"]),
        ("VERIFICATION", ["no_response"]),
        ("MRM_REQUESTED", ["verified"]),
        ("DECELERATING", ["accepted"]),
        ("STOPPED", ["stopped"]),
    ]
    assert all(line["t"] == 1_797_000_000.0 for line in log)
    assert all(line["score"] >= 0.45 for line in log)
    assert log[0]["families"]["CARDIAC"]["score"] == pytest.approx(0.95)


def test_a_rejection_is_logged_with_the_ecus_reason_code(make_rig):
    rig = make_rig("cardiac")
    rig.ecu.force_reject = ReasonCode.SEQUENCE_NOT_OBSERVED
    rig.run_until(S.MRM_REQUESTED)
    rig.tick()
    rejected = [line for line in app_log() if line["reasons"][0] == "rejected"]
    assert [(line["state"], line["reasons"]) for line in rejected] == [
        ("MONITORING", ["rejected", "SEQUENCE_NOT_OBSERVED"])]


@pytest.mark.parametrize("scenario", ["cardiac", "seizure", "sensor_loss"])
def test_the_log_never_holds_the_event_class_hints_or_samples(make_rig, scenario):
    rig = make_rig(scenario)
    rig.run(20.0)
    text = (keys.state_dir() / LOG_NAME).read_text()
    assert text
    assert not [word for word in FORBIDDEN if word.lower() in text.lower()]
    assert {key for line in app_log() for key in line} == {"t", "state", "score", "families",
                                                           "reasons"}
