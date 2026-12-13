"""Spoken answer to a challenge: the laptop's rules (docs/voice-agent-plan.md 3.2, a to d)."""

import asyncio
import warnings
from collections import Counter

import pytest

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient`")
    from starlette.testclient import TestClient

from test_hmi_server import (
    GOOD,
    ORIGIN,
    TOKEN,
    RecordingEvidence,
    RecordingSamples,
    next_non_heartbeat,
    pair,
    wait_until,
)

from salus.hmi import schema
from salus.hmi.server import CODE_DIGITS, PhoneHmi, create_app
from salus.protocol.ids import Family, SystemState
from salus.protocol.interfaces import Hint, HmiEvent


def hmi_with(*codes: int) -> PhoneHmi:
    draws = iter(codes)
    return PhoneHmi(draw=lambda: next(draws))


def alert(hmi: PhoneHmi, challenge_id: int, state=SystemState.ALERT) -> None:
    asyncio.run(hmi.publish(HmiEvent(state, challenge_id=challenge_id)))


def test_the_right_digit_answers_once():
    hmi = hmi_with(6)
    alert(hmi, 1)
    assert hmi.code == 6
    assert hmi.take_voice(1, 6, now=0.0) is None
    assert hmi.take_voice(1, 6, now=1.0) == "stale_challenge"  # one use per challenge
    assert hmi.take_response(1, now=1.0) is False  # nor a tap after it


def test_a_wrong_digit_is_refused_and_only_two_tries_count():
    hmi = hmi_with(6)
    alert(hmi, 1)
    assert hmi.take_voice(1, 5, now=0.0) == "wrong_digit"
    assert hmi.take_voice(1, 4, now=0.1) == "wrong_digit"
    assert hmi.take_voice(1, 6, now=0.2) == "voice_tries"  # cannot try all eight
    assert hmi.take_response(1, now=0.3) is True  # the tap still works


def test_the_digit_is_new_for_each_challenge_and_kept_into_verification():
    hmi = hmi_with(3, 8)
    alert(hmi, 1)
    alert(hmi, 1, SystemState.VERIFICATION)
    assert hmi.code == 3  # same challenge: same digit
    alert(hmi, 2)
    assert hmi.code == 8
    assert hmi.take_voice(1, 3, now=0.0) == "stale_challenge"


def test_no_digit_and_no_voice_outside_a_challenge():
    hmi = hmi_with(4)
    alert(hmi, 1)
    asyncio.run(hmi.publish(HmiEvent(SystemState.DECELERATING, challenge_id=1)))
    assert hmi.code is None
    assert hmi.take_voice(1, 4, now=0.0) == "stale_challenge"  # a stop is cancelled by wire only


def test_one_voice_cancel_per_minute():
    hmi = hmi_with(4, 4, 4)
    alert(hmi, 1)
    assert hmi.take_voice(1, 4, now=100.0) is None
    alert(hmi, 2)
    assert hmi.take_voice(2, 4, now=130.0) == "voice_budget"
    assert hmi.take_response(2, now=130.0) is True  # the voice gap does not apply to taps
    alert(hmi, 3)
    assert hmi.take_voice(3, 4, now=220.5) is None  # past the shared phone budget window too


def test_the_default_draw_uses_all_eight_digits_and_no_others():
    hmi = PhoneHmi()
    seen = Counter()
    for challenge in range(800):
        alert(hmi, challenge)
        seen[hmi.code] += 1
    assert set(seen) == set(CODE_DIGITS)


@pytest.mark.parametrize("raw", [
    '{"type": "voice_response", "challenge_id": 1, "digit": 1}',
    '{"type": "voice_response", "challenge_id": 1, "digit": 10}',
    '{"type": "voice_response", "challenge_id": 1, "digit": "6"}',
    '{"type": "voice_response", "challenge_id": 1, "digit": 6, "confidence": 0.9}',
])
def test_voice_messages_are_strict(raw):
    with pytest.raises(ValueError):
        schema.parse(raw)


def test_end_to_end_the_code_goes_out_and_the_spoken_digit_comes_back():
    evidence = RecordingEvidence()
    app = create_app(evidence, RecordingSamples(), TOKEN, lambda: 100.0, hmi=hmi_with(7),
                     allowed_origins={ORIGIN}, auth_timeout_s=0.3)
    with TestClient(app, base_url="https://192.168.1.20:8443") as client, \
            client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        alert(app.state.hmi, 5)
        message = next_non_heartbeat(ws)
        assert (message["challenge_id"], message["code"]) == (5, 7)
        ws.send_json({"type": "voice_response", "challenge_id": 5, "digit": 2})
        assert wait_until(lambda: app.state.stats.rejected["wrong_digit"] == 1)
        ws.send_json({"type": "voice_response", "challenge_id": 5, "digit": 7})
        assert wait_until(lambda: evidence.items)
    item = evidence.items[0]
    assert (item.family, item.source, item.hint) == (Family.RESPONSIVENESS, "phone-voice",
                                                     Hint.RESPONDED)
