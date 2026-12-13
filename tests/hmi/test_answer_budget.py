"""The phone may cancel only a limited number of alerts in a row (taps and voice together).

Without a budget, tapping "I'm OK" over and over would postpone a stop for ever: each tap
returns the DMS to MONITORING and the next alert follows about a second later. A driver who is
really fine can still cancel with the pedals or the steering wheel, which are never budgeted.
"""

import asyncio
import json

from salus.hmi.server import (
    PHONE_ANSWER_WINDOW_S,
    PHONE_ANSWERS_PER_WINDOW,
    STATE_FRAME_CHARS,
    PhoneHmi,
    event_message,
)
from salus.protocol.ids import EventClass, SystemState
from salus.protocol.interfaces import HmiEvent


def alert(hmi: PhoneHmi, challenge_id: int, state=SystemState.ALERT) -> None:
    asyncio.run(hmi.publish(HmiEvent(state, challenge_id=challenge_id)))


def test_taps_beyond_the_budget_are_refused():
    hmi = PhoneHmi(draw=lambda: 5, clock=lambda: 0.0)
    for challenge in range(1, PHONE_ANSWERS_PER_WINDOW + 1):
        alert(hmi, challenge)
        assert hmi.take_response(challenge, now=float(challenge)) is True
    alert(hmi, 99)
    assert hmi.take_response(99, now=10.0) is False


def test_voice_and_taps_share_one_budget():
    hmi = PhoneHmi(draw=lambda: 5, clock=lambda: 0.0)
    alert(hmi, 1)
    assert hmi.take_voice(1, 5, now=0.0) is None
    for challenge in range(2, PHONE_ANSWERS_PER_WINDOW + 1):
        alert(hmi, challenge)
        assert hmi.take_response(challenge, now=float(challenge)) is True
    alert(hmi, 50)
    assert hmi.take_response(50, now=20.0) is False
    assert hmi.take_voice(50, 5, now=70.0) == "answer_budget"


def test_the_budget_refills_after_the_window():
    hmi = PhoneHmi(draw=lambda: 5, clock=lambda: 0.0)
    for challenge in range(1, PHONE_ANSWERS_PER_WINDOW + 1):
        alert(hmi, challenge)
        hmi.take_response(challenge, now=0.0)
    alert(hmi, 9)
    assert hmi.take_response(9, now=PHONE_ANSWER_WINDOW_S + 0.1) is True


def test_the_phone_is_told_when_it_can_no_longer_answer():
    hmi = PhoneHmi(draw=lambda: 5, clock=lambda: 1.0)
    alert(hmi, 1)
    assert hmi.last_message["answer"] is True
    for challenge in range(1, PHONE_ANSWERS_PER_WINDOW + 1):
        alert(hmi, challenge)
        hmi.take_response(challenge, now=1.0)
    alert(hmi, 7)
    assert hmi.last_message["answer"] is False
    assert hmi.last_message["code"] is None  # no digit to say when voice cannot count


def test_every_state_frame_has_the_same_length():
    """The frame travels in TLS; its length must not tell a cardiac stop from a seizure."""
    lengths = set()
    for cls in EventClass:
        for lost in (None, "x" * 64):
            for code in (None, 7):
                event = HmiEvent(SystemState.STOPPED, challenge_id=0xFFFF_FFFF, first_aid=cls,
                                 lost_sensor=lost)
                lengths.add(len(json.dumps(event_message(event, code))))
    lengths.add(len(json.dumps(event_message(HmiEvent(SystemState.MONITORING)))))
    assert lengths == {STATE_FRAME_CHARS}
