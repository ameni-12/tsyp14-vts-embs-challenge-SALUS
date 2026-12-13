"""Demo mode: synthetic raw signals through the real pipelines, and the shared live readings."""

import pytest

from salus.protocol.interfaces import Hint
from salus.sensors import ecg
from salus.sensors.adapters import PhoneSignals
from salus.sensors.demo import DemoFeeder
from salus.sensors.readings import STALE_S, Readings

EVENT_AT = 20.0


class _Sink:
    def __init__(self):
        self.items = []

    def put(self, evidence):
        self.items.append(evidence)


def _run(story, seconds, ecg_model=None):
    t = [1000.0]
    clock = lambda: t[0]
    readings = Readings(clock)
    phone = PhoneSignals(clock=clock, readings=readings, label="simulated")
    feeder = DemoFeeder(story, phone, readings, ecg_model=ecg_model, event_at_s=EVENT_AT,
                        clock=clock)
    feeder.prepare(t[0])
    sink, snaps = _Sink(), {}
    for step in range(int(seconds * 10)):
        t[0] = 1000.0 + step / 10
        feeder.tick(t[0], sink)
        if step % 5 == 0:
            sink.items += phone.evaluate(t[0])
        if step % 10 == 0:
            snaps[step // 10] = readings.snapshot()
    return sink.items, snaps


@pytest.fixture(scope="module")
def cardiac():
    return _run("cardiac", EVENT_AT + 25, ecg.BeatModel.load())


def _last(items, source, after):
    return [e for e in items if e.source == source and e.t >= 1000.0 + after]


def test_cardiac_story_reads_normal_before_the_event(cardiac):
    _, snaps = cardiac
    before = snaps[int(EVENT_AT) - 2]
    assert 65 < before["pulse"]["hr_bpm"] < 90 and before["pulse"]["quality"] == "good"
    assert before["motion"]["state"] == "normal" and before["eyes"]["head"] == "up"
    assert before["ecg"]["ventricular_pct"] > 0  # extra beats start 15 s before the event
    assert all(group["source"] == "simulated" for group in before.values())


def test_cardiac_story_gives_pulse_loss_and_collapse_through_the_real_pipelines(cardiac):
    items, snaps = cardiac
    pulse = _last(items, "phone_ppg", EVENT_AT + 15)
    wheel = _last(items, "phone_imu", EVENT_AT + 5)
    face = _last(items, "demo-face", EVENT_AT + 5)
    assert pulse and all(e.hint is Hint.PULSE_LOSS and e.score > 0.9 for e in pulse)
    assert wheel and all(e.hint is Hint.COLLAPSE for e in wheel)
    assert face and all(e.score > 0.5 for e in face)
    after = snaps[int(EVENT_AT) + 20]
    assert after["pulse"]["hr_bpm"] is None and after["ecg"]["hr_bpm"] is None
    assert after["eyes"] == {"source": "simulated", "state": "closed", "head": "down"}


def test_seizure_story_gives_rhythmic_motion_and_a_fast_pulse():
    items, snaps = _run("seizure", EVENT_AT + 15)
    wheel = _last(items, "phone_imu", EVENT_AT + 5)
    assert wheel and all(e.hint is Hint.RHYTHMIC_MOTION for e in wheel)
    assert snaps[int(EVENT_AT) + 14]["pulse"]["hr_bpm"] > 120


def test_normal_story_never_fires():
    items, _ = _run("normal", 40)
    assert all(e.score < 0.5 for e in items if e.t > 1012.0)


@pytest.mark.parametrize("bad", [{"story": "heart"}, {"event_at_s": 1.0}])
def test_demo_refuses_bad_settings(bad):
    kw = {"story": "cardiac", "event_at_s": 40.0, **bad}
    with pytest.raises(ValueError):
        DemoFeeder(kw.pop("story"), None, Readings(), **kw)


def test_readings_go_stale_and_refuse_unknown_fields():
    t = [0.0]
    r = Readings(lambda: t[0])
    r.update("pulse", "phone", hr_bpm=70.0, quality="good", irregular_pct=3)
    assert r.snapshot()["pulse"]["hr_bpm"] == 70.0
    assert "pulse 70 bpm good, irregular 3 % (phone)" in r.line()
    t[0] = STALE_S + 0.1
    assert r.snapshot() == {} and r.line() == "no live readings"
    with pytest.raises(ValueError):
        r.update("pulse", "phone", diagnosis="x")
    with pytest.raises(ValueError):
        r.update("blood", "phone")
