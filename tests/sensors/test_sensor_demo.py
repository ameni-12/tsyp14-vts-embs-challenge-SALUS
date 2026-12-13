"""Demo mode: synthetic signals sent as the hardware would send them, through the real pipelines.

The phone sits on the dashboard and only talks to the driver; the signals come from virtual
hardware: the grip pulse board (signed serial batches), the steering-wheel motion sensor, the
seat belt (ECG and breathing) and the driver camera.
"""

import pytest

from salus.protocol.interfaces import Hint
from salus.sensors import ecg
from salus.sensors.demo import LENGTH_S, TRIGGER_LEAD_S, DemoFeeder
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
    feeder = DemoFeeder(story, readings, ecg_model=ecg_model, event_at_s=EVENT_AT, clock=clock)
    feeder.prepare(t[0])
    board, wheel = feeder.pulse_board, feeder.wheel
    sink, snaps = _Sink(), {}
    for step in range(int(seconds * 20)):
        t[0] = 1000.0 + step / 20
        feeder.tick(t[0], sink)
        board.poll()
        if step % 10 == 0:
            sink.items += [board.evaluate(t[0]), wheel.evaluate(t[0])]
        if step % 20 == 0:
            snaps[step // 20] = readings.snapshot()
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
    assert 10 < before["breathing"]["rate_bpm"] < 18
    assert all(group["source"] == "simulated" for group in before.values())


def test_cardiac_story_gives_pulse_loss_and_collapse_through_the_real_pipelines(cardiac):
    items, snaps = cardiac
    pulse = _last(items, "board_ppg", EVENT_AT + 15)
    wheel = _last(items, "wheel_imu", EVENT_AT + 5)
    face = _last(items, "driver_camera", EVENT_AT + 5)
    assert pulse and all(e.hint is Hint.PULSE_LOSS and e.score > 0.9 for e in pulse)
    assert wheel and all(e.hint is Hint.COLLAPSE for e in wheel)
    assert face and all(e.score > 0.5 for e in face)
    after = snaps[int(EVENT_AT) + 20]
    assert after["pulse"]["hr_bpm"] is None and after["ecg"]["hr_bpm"] is None
    assert after["ecg"]["rhythm"] == "NO_BEATS"
    assert after["breathing"]["rate_bpm"] == 0.0
    assert after["eyes"] == {"source": "simulated", "state": "closed", "head": "down"}
    # The car stops about 16 s after the event and the report is sealed then: breathing must
    # already read stopped, or the report says a driver in arrest breathes normally.
    assert snaps[int(EVENT_AT) + 14]["breathing"]["rate_bpm"] == 0.0


def test_the_pulse_comes_from_signed_board_batches(cardiac):
    items, _ = cardiac
    assert any(e.source == "board_ppg" and e.sqi > 0.5 for e in items)
    assert not any(e.source in ("phone_ppg", "phone_imu") for e in items)  # phone: dashboard only


def test_seizure_story_gives_rhythmic_motion_a_fast_pulse_and_fast_breathing():
    items, snaps = _run("seizure", EVENT_AT + 35)
    wheel = _last(items, "wheel_imu", EVENT_AT + 5)
    assert wheel and all(e.hint is Hint.RHYTHMIC_MOTION for e in wheel)
    late = snaps[int(EVENT_AT) + 34]
    assert late["pulse"]["hr_bpm"] > 120
    assert late["breathing"]["rate_bpm"] > 22


def test_normal_story_never_fires():
    items, _ = _run("normal", 40)
    assert all(e.score < 0.5 for e in items if e.t > 1012.0)


@pytest.mark.parametrize("bad", [{"story": "heart"}, {"event_at_s": 1.0}])
def test_demo_refuses_bad_settings(bad):
    kw = {"story": "cardiac", "event_at_s": 40.0, **bad}
    with pytest.raises(ValueError):
        DemoFeeder(kw.pop("story"), Readings(), **kw)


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


# --- live trigger: the demo console starts the event when the presenter presses the button ---

def _run_live(seconds, actions, ecg_model=None):
    """Start on the normal story; `actions` maps a second to the story to switch to then."""
    t = [1000.0]
    clock = lambda: t[0]
    readings = Readings(clock)
    feeder = DemoFeeder("normal", readings, ecg_model=ecg_model, clock=clock)
    feeder.prepare(t[0])
    board, wheel = feeder.pulse_board, feeder.wheel
    sink, snaps, events = _Sink(), {}, {}
    for step in range(int(seconds * 20)):
        t[0] = 1000.0 + step / 20
        if step % 20 == 0 and step // 20 in actions:
            events[step // 20] = feeder.trigger(actions[step // 20])
        feeder.tick(t[0], sink)
        board.poll()
        if step % 10 == 0:
            sink.items += [board.evaluate(t[0]), wheel.evaluate(t[0])]
        if step % 20 == 0:
            snaps[step // 20] = readings.snapshot()
    return feeder, sink.items, snaps, events


@pytest.fixture(scope="module")
def live_cardiac():
    return _run_live(EVENT_AT + 25, {int(EVENT_AT): "cardiac"}, ecg.BeatModel.load())


def test_a_live_trigger_starts_the_cardiac_event_at_the_button_press(live_cardiac):
    feeder, items, snaps, events = live_cardiac
    assert events[int(EVENT_AT)] == pytest.approx(EVENT_AT + TRIGGER_LEAD_S)
    assert feeder.story == "cardiac"
    quiet = [e for e in items if 1012.0 < e.t < 1000.0 + EVENT_AT]
    assert quiet and all(e.score < 0.5 for e in quiet)  # nothing before the press
    event = EVENT_AT + TRIGGER_LEAD_S
    pulse = _last(items, "board_ppg", event + 15)
    wheel = _last(items, "wheel_imu", event + 5)
    face = _last(items, "driver_camera", event + 5)
    assert pulse and all(e.hint is Hint.PULSE_LOSS for e in pulse)
    assert wheel and all(e.hint is Hint.COLLAPSE for e in wheel)
    assert face and all(e.score > 0.5 for e in face)
    after = snaps[int(EVENT_AT) + 23]
    assert after["ecg"]["rhythm"] == "NO_BEATS" and after["breathing"]["rate_bpm"] == 0.0
    assert all(group["source"] == "simulated" for group in after.values())


def test_the_pulse_board_session_survives_a_live_trigger(live_cardiac):
    feeder, items, _, _ = live_cardiac
    assert feeder.pulse_board.problem is None
    assert any(e.source == "board_ppg" and e.sqi > 0.5 and e.t > 1000.0 + EVENT_AT
               for e in items)


def test_back_to_normal_ends_the_event_live():
    feeder, items, snaps, _ = _run_live(50, {12: "seizure", 25: "normal"})
    assert feeder.story == "normal" and feeder.status()["event_at_s"] is None
    wheel = [e for e in items if e.source == "wheel_imu"]
    assert any(e.hint is Hint.RHYTHMIC_MOTION for e in wheel if 1018 < e.t < 1025)
    assert all(e.hint is not Hint.RHYTHMIC_MOTION for e in wheel if e.t > 1035)
    assert 10 < snaps[49]["breathing"]["rate_bpm"] < 18


def test_a_live_trigger_refuses_bad_stories_and_an_unstarted_demo():
    feeder = DemoFeeder("normal", Readings(), clock=lambda: 0.0)
    with pytest.raises(RuntimeError):
        feeder.trigger("cardiac", 0.0)
    feeder.prepare(0.0)
    with pytest.raises(ValueError):
        feeder.trigger("heart", 1.0)
    with pytest.raises(ValueError):
        feeder.trigger("cardiac", LENGTH_S)  # no signal left after the event
    assert feeder.story == "normal"


def test_status_reports_the_story_and_the_time_since_the_event():
    feeder = DemoFeeder("normal", Readings(), clock=lambda: 0.0)
    feeder.prepare(100.0)
    assert feeder.status(105.0) == {"story": "normal", "elapsed_s": 5.0, "event_at_s": None,
                                    "since_event_s": None}
    feeder.trigger("cardiac", 110.0)
    assert feeder.status(115.0)["since_event_s"] == pytest.approx(5.0 - TRIGGER_LEAD_S)


async def test_retell_builds_the_signals_off_the_event_loop():
    t = [50.0]
    feeder = DemoFeeder("normal", Readings(), clock=lambda: t[0])
    feeder.prepare(0.0)
    assert await feeder.retell("seizure") == pytest.approx(50.0 + TRIGGER_LEAD_S)
    assert feeder.story == "seizure"
