"""The assistant's HTTPS endpoints, served on their own port next to the phone page.

    POST /assistant/turn          body: the recorded audio (audio/mp4, audio/m4a, audio/wav...)
                                  headers: Authorization: Bearer <pairing token>
                                           X-Salus-Lang: tn | fr | en   (optional, default tn)
        200 {"kind": "say", "heard", "say", "language", "emotion", "topic", "audio": "/assistant/audio/<id>"}
                                  "audio": null when only the voice service failed: show the text
        200 {"kind": "line", "heard", "line": "L50", "topic"}       play the recorded line
        409 {"kind": "closed"}       not normal driving (or an alert began during the turn)
        429 {"kind": "busy", "reason"}  one turn at a time, rate-limited
        503 {"kind": "unavailable"}  a service failed or timed out: nothing to play
    GET  /assistant/audio/<id>    the reply's mp3, for 60 s (same Authorization header)
    GET  /assistant/status        {"open": bool}

A native app sends no Origin header; a request that has one comes from a web page and is
refused, so no website the driver visits can use the assistant. Nothing heard or said is
logged: only the timing of each step and the topic.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
import time
from collections.abc import Callable
from typing import Protocol

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from salus.assistant.clients import ServiceError
from salus.assistant.policy import (
    MAX_HEARD_CHARS,
    NOT_UNDERSTOOD,
    Gate,
    History,
    Limiter,
    Reply,
    local_topic,
    shape_reply,
)

log = logging.getLogger(__name__)

MAX_AUDIO_BYTES = 2 * 1024 * 1024  # about 2 minutes of AAC; a spoken question is a few seconds
AUDIO_TTL_S = 60.0
TURN_TIMEOUT_S = 15.0
AUDIO_TYPES = ("audio/mp4", "audio/m4a", "audio/x-m4a", "audio/aac", "audio/wav",
               "audio/x-wav", "audio/webm", "audio/ogg", "audio/mpeg", "audio/3gpp")
SECURITY_HEADERS = {
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
}


class Speech(Protocol):
    async def transcribe(self, audio: bytes, mime: str, lang: str) -> str: ...
    async def speak(self, text: str, lang: str, emotion: str) -> bytes: ...


class Brain(Protocol):
    async def reply(self, history: list[tuple[str, str]], situation: dict, heard: str) -> object: ...


class Closed(Exception):
    """The gate closed (an alert began) while the turn was running."""


class AudioStore:
    """Reply audio waiting for the phone to fetch it; dropped when the gate closes."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._items: dict[str, tuple[float, bytes]] = {}

    def put(self, audio: bytes) -> str:
        self._expire()
        audio_id = secrets.token_urlsafe(16)
        self._items[audio_id] = (self._clock() + AUDIO_TTL_S, audio)
        return audio_id

    def get(self, audio_id: str) -> bytes | None:
        self._expire()
        item = self._items.get(audio_id)
        return item[1] if item else None

    def clear(self) -> None:
        self._items.clear()

    def _expire(self) -> None:
        now = self._clock()
        for key in [k for k, (until, _) in self._items.items() if until < now]:
            del self._items[key]


def create_assistant_app(gate: Gate, token: str, speech: Speech, brain: Brain,
                         clock: Callable[[], float] = time.monotonic,
                         limiter: Limiter | None = None) -> FastAPI:
    if len(token) < 22:
        raise ValueError("pairing token must carry at least 128 bits")
    token_bytes = token.encode()
    limiter = limiter or Limiter(clock)
    history = History(clock)
    audio = AudioStore(clock)
    running: set[asyncio.Task] = set()

    def drop_running() -> None:  # an alert began: stop waiting for the services at once
        for task in running:
            task.cancel()

    gate.on_close(history.clear)
    gate.on_close(audio.clear)
    gate.on_close(drop_running)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("origin") is not None:
            response = JSONResponse({"kind": "refused"}, status_code=403)
        else:
            auth = request.headers.get("authorization", "")
            given = auth[7:].encode() if auth.startswith("Bearer ") else b""
            if not hmac.compare_digest(given, token_bytes):
                response = JSONResponse({"kind": "refused"}, status_code=401)
            else:
                response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.get("/assistant/status")
    async def status() -> dict:
        return {"open": gate.open}

    @app.get("/assistant/audio/{audio_id}")
    async def get_audio(audio_id: str) -> Response:
        data = audio.get(audio_id)
        if data is None:
            return JSONResponse({"kind": "gone"}, status_code=404)
        return Response(data, media_type="audio/mpeg")

    async def read_body(request: Request) -> bytes | None:
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_AUDIO_BYTES:
                return None
            chunks.append(chunk)
        return b"".join(chunks)

    def checked(epoch: int) -> None:
        if not gate.still(epoch):
            raise Closed

    async def speak_or_none(reply: Reply) -> bytes | None:
        """The answer is already written: a voice outage leaves it to be read, not lost."""
        try:
            return await speech.speak(reply.say, reply.language, reply.emotion)
        except (ServiceError, OSError, httpx.HTTPError) as error:
            log.warning("assistant voice failed, text only: %s", type(error).__name__)
            return None

    async def run_turn(epoch: int, body: bytes, mime: str, lang: str) -> dict:
        t0 = clock()
        heard = (await speech.transcribe(body, mime, lang))[:MAX_HEARD_CHARS]
        checked(epoch)
        t1 = clock()
        if not heard:
            reply: Reply = Reply("line", line=NOT_UNDERSTOOD, topic="other")
        elif local_topic(heard) is not None:
            reply = shape_reply(None, heard)  # a fixed line: never waits for the model
        else:
            raw = await brain.reply(history.get(), gate.context(), heard)
            checked(epoch)
            reply = shape_reply(raw, heard)
        t2 = clock()
        result: dict = {"kind": reply.kind, "heard": heard, "topic": reply.topic}
        if reply.kind == "line":
            result["line"] = reply.line
        else:
            data = await speak_or_none(reply)
            checked(epoch)
            history.add(heard, reply.say)
            result.update(say=reply.say, language=reply.language, emotion=reply.emotion,
                          audio=None if data is None else f"/assistant/audio/{audio.put(data)}")
        log.info("assistant turn: stt %.2f s, reply %.2f s, voice %.2f s, topic %s",
                 t1 - t0, t2 - t1, clock() - t2, reply.topic)
        return result

    @app.post("/assistant/turn")
    async def turn(request: Request) -> JSONResponse:
        if not gate.open:
            return JSONResponse({"kind": "closed"}, status_code=409)
        mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if mime not in AUDIO_TYPES:
            return JSONResponse({"kind": "refused", "reason": "audio_type"}, status_code=415)
        lang = request.headers.get("x-salus-lang", "tn")
        if lang not in ("tn", "fr", "en"):
            lang = "tn"
        reason = limiter.try_start()
        if reason is not None:
            return JSONResponse({"kind": "busy", "reason": reason}, status_code=429)
        try:
            body = await read_body(request)
            if not body:
                return JSONResponse({"kind": "refused", "reason": "audio_size"}, status_code=413)
            epoch = gate.epoch
            task = asyncio.ensure_future(
                asyncio.wait_for(run_turn(epoch, body, mime, lang), TURN_TIMEOUT_S))
            running.add(task)
            try:
                result = await task
            except asyncio.CancelledError:
                if not task.cancelled():
                    task.cancel()
                    raise  # the request itself was cancelled, not the turn
                raise Closed from None
            finally:
                running.discard(task)
            return JSONResponse(result)
        except Closed:
            return JSONResponse({"kind": "closed"}, status_code=409)
        except (ServiceError, TimeoutError, OSError, httpx.HTTPError, ValueError) as error:
            # never a traceback (or a key, or what was heard) to the phone or the log
            log.warning("assistant turn failed: %s", type(error).__name__)
            return JSONResponse({"kind": "unavailable"}, status_code=503)
        finally:
            limiter.finish()

    return app
