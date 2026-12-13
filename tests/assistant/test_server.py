"""The assistant's endpoints with fake speech and a fake model: no network, no keys."""

import asyncio
import json

import httpx
import pytest

from salus.assistant.clients import Gemini, Keys, ServiceError, Tapra
from salus.assistant.policy import Gate, Limiter
from salus.assistant.server import MAX_AUDIO_BYTES, create_assistant_app
from salus.protocol.ids import EventClass, SystemState
from salus.protocol.interfaces import HmiEvent

TOKEN = "T" * 22
AUTH = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "audio/mp4"}
AUDIO = b"\x00\x00\x00\x18ftypM4A fake audio"


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class FakeSpeech:
    def __init__(self, heard="chniya el jaw lyoum?") -> None:
        self.heard = heard
        self.spoken: list[tuple[str, str, str]] = []
        self.hold: asyncio.Event | None = None
        self.fail = False
        self.voice_fails = False

    async def transcribe(self, audio, mime, lang):
        if self.hold is not None:
            await self.hold.wait()
        if self.fail:
            raise ServiceError("speech-to-text HTTP 500")
        return self.heard

    async def speak(self, text, lang, emotion):
        self.spoken.append((text, lang, emotion))
        if self.voice_fails:
            raise ServiceError("text-to-speech HTTP 503")
        return b"ID3 mp3"


class FakeBrain:
    def __init__(self, raw=None) -> None:
        self.raw = raw if raw is not None else {
            "say": "El jaw behi lyoum [pause] rod belek.", "language": "tn",
            "emotion": "happy", "topic": "chat"}
        self.calls: list[tuple[list, dict, str]] = []

    async def reply(self, history, situation, heard):
        self.calls.append((history, situation, heard))
        return self.raw


@pytest.fixture
async def world():
    clock, gate = Clock(), Gate(Clock())
    speech, brain = FakeSpeech(), FakeBrain()
    app = create_assistant_app(gate, TOKEN, speech, brain, clock,
                               Limiter(clock, gap_s=0.0, per_window=100))
    await gate.publish(HmiEvent(SystemState.MONITORING))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://laptop") as client:
        yield {"client": client, "gate": gate, "speech": speech, "brain": brain, "clock": clock}


async def turn(world, headers=AUTH, content=AUDIO):
    return await world["client"].post("/assistant/turn", headers=headers, content=content)


async def test_a_turn_returns_text_and_fetchable_audio(world):
    response = await turn(world)
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "say" and body["heard"] == "chniya el jaw lyoum?"
    assert body["say"] == "El jaw behi lyoum [pause] rod belek." and body["emotion"] == "happy"
    audio = await world["client"].get(body["audio"], headers=AUTH)
    assert audio.content == b"ID3 mp3" and audio.headers["content-type"] == "audio/mpeg"
    assert world["speech"].spoken == [(body["say"], "tn", "happy")]


async def test_the_model_sees_the_situation_and_earlier_turns(world):
    await turn(world)
    await turn(world)
    history, situation, _heard = world["brain"].calls[1]
    assert situation["state"] == "MONITORING"
    assert history == [("chniya el jaw lyoum?", "El jaw behi lyoum [pause] rod belek.")]


@pytest.mark.parametrize("headers", [
    {"Content-Type": "audio/mp4"},
    {"Authorization": "Bearer wrong-token-wrong-token", "Content-Type": "audio/mp4"},
    {**AUTH, "Origin": "https://evil.example"},
])
async def test_no_token_or_a_web_page_is_refused(world, headers):
    response = await turn(world, headers)
    assert response.status_code in (401, 403)
    assert world["brain"].calls == []


async def test_closed_outside_normal_driving(world):
    for state in (SystemState.SUSPECT, SystemState.ALERT, SystemState.STOPPED):
        await world["gate"].publish(HmiEvent(state, challenge_id=1))
        response = await turn(world)
        assert (response.status_code, response.json()) == (409, {"kind": "closed"})
    assert world["brain"].calls == []


async def test_an_alert_during_a_turn_drops_it_at_once(world):
    world["speech"].hold = asyncio.Event()
    pending = asyncio.create_task(turn(world))
    await asyncio.sleep(0.05)
    await world["gate"].publish(HmiEvent(SystemState.ALERT, challenge_id=7))
    response = await asyncio.wait_for(pending, 1.0)
    assert (response.status_code, response.json()) == (409, {"kind": "closed"})
    assert world["brain"].calls == [] and world["speech"].spoken == []


async def test_an_alert_forgets_the_conversation_and_its_audio(world):
    body = (await turn(world)).json()
    await world["gate"].publish(HmiEvent(SystemState.ALERT, challenge_id=1))
    await world["gate"].publish(HmiEvent(SystemState.MONITORING))
    assert (await world["client"].get(body["audio"], headers=AUTH)).status_code == 404
    await turn(world)
    assert world["brain"].calls[-1][0] == []


async def test_unwell_never_reaches_the_model(world):
    world["speech"].heard = "Ana mridh, 9albi yoja3ni"
    body = (await turn(world)).json()
    assert body == {"kind": "line", "heard": "Ana mridh, 9albi yoja3ni", "topic": "unwell",
                    "line": "L50"}
    assert world["brain"].calls == [] and world["speech"].spoken == []


async def test_nothing_heard_gives_not_understood(world):
    world["speech"].heard = ""
    assert (await turn(world)).json()["line"] == "L57"


async def test_service_failure_is_unavailable_without_details(world):
    world["speech"].fail = True
    response = await turn(world)
    assert (response.status_code, response.json()) == (503, {"kind": "unavailable"})


async def test_a_voice_outage_still_returns_the_written_answer(world):
    world["speech"].voice_fails = True
    response = await turn(world)
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == "say" and body["audio"] is None
    assert body["say"] == "El jaw behi lyoum [pause] rod belek."


async def test_audio_limits(world):
    too_big = await turn(world, content=b"x" * (MAX_AUDIO_BYTES + 1))
    assert too_big.status_code == 413
    empty = await turn(world, content=b"")
    assert empty.status_code == 413
    wrong = await turn(world, headers={**AUTH, "Content-Type": "text/plain"})
    assert wrong.status_code == 415


async def test_one_turn_at_a_time():
    clock, gate, speech = Clock(), Gate(Clock()), FakeSpeech()
    speech.hold = asyncio.Event()
    app = create_assistant_app(gate, TOKEN, speech, FakeBrain(), clock, Limiter(clock))
    await gate.publish(HmiEvent(SystemState.MONITORING))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="https://laptop") as client:
        first = asyncio.create_task(client.post("/assistant/turn", headers=AUTH, content=AUDIO))
        await asyncio.sleep(0.05)
        second = await client.post("/assistant/turn", headers=AUTH, content=AUDIO)
        assert (second.status_code, second.json()["reason"]) == (429, "busy")
        speech.hold.set()
        assert (await first).status_code == 200


async def test_medical_class_from_a_stop_never_reaches_the_model(world):
    await world["gate"].publish(HmiEvent(SystemState.STOPPED, first_aid=EventClass.C2_SEIZURE))
    await world["gate"].publish(HmiEvent(SystemState.MONITORING))
    await turn(world)
    assert "SEIZURE" not in repr(world["brain"].calls)


async def test_status_and_security_headers(world):
    response = await world["client"].get("/assistant/status", headers=AUTH)
    assert response.json() == {"open": True}
    assert response.headers["cache-control"] == "no-store"


# ---- the real clients against a fake network ----------------------------------------------

async def test_clients_put_keys_only_in_headers():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "transcriptions" in request.url.path:
            return httpx.Response(200, json={"text": " ahla "})
        if "speech" in request.url.path:
            return httpx.Response(200, content=b"ID3")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"text": '{"say": "Ahla", "language": "tn", "emotion": "", "topic": "chat"}'}]}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        tapra = Tapra("tapra_sk_live_SECRET1", http)
        gemini = Gemini("GEMINI_SECRET2", "gemini-4-hydrogen", http)
        assert await tapra.transcribe(AUDIO, "audio/mp4", "tn") == "ahla"
        assert await tapra.speak("Ahla", "tn", "happy") == b"ID3"
        assert (await gemini.reply([], {"state": "MONITORING"}, "ahla"))["say"] == "Ahla"
    for request in seen:
        assert "SECRET" not in str(request.url)
        assert b"SECRET" not in request.content
    assert seen[0].headers["authorization"] == "Bearer tapra_sk_live_SECRET1"
    assert seen[2].headers["x-goog-api-key"] == "GEMINI_SECRET2"
    assert "gemini-4-hydrogen:generateContent" in str(seen[2].url)


async def test_gemini_blocked_or_cut_off_is_a_service_error_with_the_reason():
    answers = [{"promptFeedback": {"blockReason": "SAFETY"}},
               {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}]}]

    def handler(request):
        return httpx.Response(200, json=answers.pop(0))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gemini = Gemini("k", "gemini-4-hydrogen", http)
        with pytest.raises(ServiceError, match="SAFETY"):
            await gemini.reply([], {}, "x")
        with pytest.raises(ServiceError, match="MAX_TOKENS"):
            await gemini.reply([], {}, "x")


async def test_gemini_json_inside_a_fence_is_read():
    def handler(request):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"text": "```json\n{\"say\": \"Ahla\", \"topic\": \"chat\"}\n```"}]}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert (await Gemini("k", "m", http).reply([], {}, "x"))["say"] == "Ahla"


async def test_thinking_is_kept_low_and_the_token_cap_generous():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"text": '{"say": "x"}'}]}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await Gemini("k", "gemini-4-hydrogen", http).reply([], {}, "x")
        await Gemini("k", "gemini-3.5-flash-lite", http).reply([], {}, "x")
    config = [b["generationConfig"] for b in bodies]
    assert config[0]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert config[1]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert config[0]["maxOutputTokens"] >= 1024


async def test_overload_and_timeouts_are_retried_then_reported(monkeypatch):
    monkeypatch.setattr("salus.assistant.clients.RETRY_WAIT_S", (0.0, 0.0, 0.0, 0.0))
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("slow")
        if len(calls) == 2:
            return httpx.Response(503, json={"error": {"message": "high demand"}})
        return httpx.Response(200, content=b"ID3")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert await Tapra("k", http, attempts=3).speak("x", "tn", "") == b"ID3"
        calls.clear()
        with pytest.raises(ServiceError, match="text-to-speech ReadTimeout"):
            await Tapra("k", http, attempts=1).speak("x", "tn", "")


async def test_a_long_retry_delay_is_not_waited_for(monkeypatch):
    def handler(request):
        return httpx.Response(429, json={"error": {"message": "quota", "details": [
            {"retryDelay": "40s"}]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(ServiceError, match="Gemini HTTP 429: quota"):
            await asyncio.wait_for(Gemini("k", "m", http, attempts=4).reply([], {}, "x"), 1.0)


async def test_service_errors_do_not_echo_the_request():
    def handler(request):
        return httpx.Response(402, json={"error": {"message": "no money"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(ServiceError) as error:
            await Tapra("tapra_sk_live_SECRET", http).speak("hello", "tn", "")
    assert "SECRET" not in str(error.value) and "402" in str(error.value)


def test_keys_need_both_and_never_print():
    with pytest.raises(SystemExit, match="GEMINI_API_KEY"):
        Keys.from_env({"TAPRA_API_KEY": "a"})
    keys = Keys.from_env({"TAPRA_API_KEY": "aaa-secret", "GEMINI_API_KEY": "bbb-secret",
                          "SALUS_GEMINI_MODEL": "gemini-4-neon"})
    assert keys.gemini_model == "gemini-4-neon"
    assert "secret" not in repr(keys)
