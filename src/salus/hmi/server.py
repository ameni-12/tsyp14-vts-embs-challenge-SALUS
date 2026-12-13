"""Phone server: the page, the pairing handshake and one WebSocket to one phone.

The phone is untrusted input. It must present the pairing token within a few seconds, only one
phone is served at a time, every message is size- and rate-limited and schema-checked, and the
server stamps all times with its own clock. The phone can say "I'm OK" to the current challenge
and nothing else: it cannot cancel a stop the car has accepted (that is a wired button).

A spoken answer (voice_response) counts as the same "I'm OK" only if it names the code digit the
laptop drew for this challenge, within two tries per challenge and one accepted voice answer per
60 s (docs/voice-agent-plan.md 3.2, rules a to d). The phone recognises the digit; it is trusted
no more than for a tap, and the code protects only against a voice that is not the driver's.
"""

import asyncio
import hmac
import ipaddress
import json
import logging
import secrets
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from salus.hmi import schema
from salus.protocol.ids import Family, SystemState
from salus.protocol.interfaces import (
    Evidence,
    EvidenceSink,
    Hint,
    HmiEvent,
    SampleBatch,
    SampleSink,
)

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
STATIC_FILES = {
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
}

AUTH_TIMEOUT_S = 2.0
IDLE_TIMEOUT_S = 5.0  # the page pings every 0.5 s; silence this long means the phone is gone
HEARTBEAT_S = 0.25  # the page shows "connection lost" after 1 s without a message
MAX_MESSAGE_BYTES = 96 * 1024  # 6 channels x 512 samples of rounded floats fit comfortably
RATE_PER_S = 20.0
BURST = 40
MAX_PENDING = 4  # sockets connected but not yet paired
QUEUE_LEN = 16

CLOSE_POLICY = 1008
CLOSE_GOING_AWAY = 1001
CLOSE_BUSY = 4409
CHALLENGE_STATES = frozenset({SystemState.ALERT, SystemState.VERIFICATION})
CODE_DIGITS = (2, 3, 4, 5, 6, 7, 8, 9)  # 0 and 1 sound like other words in Tunisian and French
VOICE_TRIES_PER_CHALLENGE = 2  # so the digit cannot be found by trying all eight
VOICE_GAP_S = 60.0  # at most one alert cancelled by voice per minute

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "content-security-policy": CSP,
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": (
        "camera=(self), accelerometer=(self), gyroscope=(self), screen-wake-lock=(self), "
        "microphone=(), geolocation=(), payment=(), usb=()"
    ),
}


@dataclass
class Stats:
    """Counters the DMS or a test can read: refused connections and rejected messages."""

    refused: Counter = field(default_factory=Counter)
    rejected: Counter = field(default_factory=Counter)
    accepted: Counter = field(default_factory=Counter)


class _Bucket:
    """Token bucket on the server clock."""

    def __init__(self, rate: float, burst: int, clock: Callable[[], float]):
        self.rate, self.burst, self.clock = rate, float(burst), clock
        self.tokens, self.last = float(burst), clock()

    def take(self) -> bool:
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + max(0.0, now - self.last) * self.rate)
        self.last = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return True
        return False


def event_message(event: HmiEvent, code: int | None = None) -> dict:
    return {
        "type": "state",
        "state": event.state.name,
        "challenge_id": event.challenge_id,
        "first_aid": event.first_aid.name if event.first_aid is not None else None,
        "lost_sensor": event.lost_sensor,
        "code": code,
    }


class PhoneHmi:
    """HmiSink that forwards events to the paired phone. Safe to call from any event loop."""

    def __init__(self, draw: Callable[[], int] | None = None) -> None:
        self._last: dict | None = None
        self._queue: asyncio.Queue | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.challenge_id: int | None = None
        self._answered: int | None = None
        self._draw = draw or (lambda: CODE_DIGITS[secrets.randbelow(len(CODE_DIGITS))])
        self.code: int | None = None
        self._voice_tries = 0
        self._last_voice_accept: float | None = None

    @property
    def connected(self) -> bool:
        return self._queue is not None

    async def publish(self, event: HmiEvent) -> None:
        if event.state in CHALLENGE_STATES and event.challenge_id is not None:
            if event.challenge_id != self.challenge_id:
                self._answered = None
                self.code = self._draw()  # a new digit for every challenge
                self._voice_tries = 0
            self.challenge_id = event.challenge_id
        else:
            self.challenge_id = None
            self.code = None
        message = event_message(event, self.code)
        self._last = message
        loop, queue = self._loop, self._queue
        if loop is None or queue is None:
            return
        try:
            loop.call_soon_threadsafe(self._enqueue, queue, message)
        except RuntimeError:  # the server loop has closed
            pass

    def take_response(self, challenge_id: int) -> bool:
        """True once for the current challenge; False if stale, absent or already answered."""
        if self.challenge_id is None or challenge_id != self.challenge_id:
            return False
        if self._answered == challenge_id:
            return False
        self._answered = challenge_id
        return True

    def take_voice(self, challenge_id: int, digit: int, now: float) -> str | None:
        """None if this spoken digit answers the current challenge; else why it was refused."""
        if self.challenge_id is None or challenge_id != self.challenge_id or self.code is None:
            return "stale_challenge"
        if self._answered == challenge_id:
            return "stale_challenge"
        if self._voice_tries >= VOICE_TRIES_PER_CHALLENGE:
            return "voice_tries"
        self._voice_tries += 1
        if self._last_voice_accept is not None and now - self._last_voice_accept < VOICE_GAP_S:
            return "voice_budget"
        if not hmac.compare_digest(str(digit).encode(), str(self.code).encode()):
            return "wrong_digit"
        self._answered = challenge_id
        self._last_voice_accept = now
        return None

    @staticmethod
    def _enqueue(queue: asyncio.Queue, message: dict) -> None:
        while queue.full():  # the newest state matters; drop the oldest
            queue.get_nowait()
        queue.put_nowait(message)

    def _attach(self) -> asyncio.Queue:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=QUEUE_LEN)
        if self._last is not None:
            self._queue.put_nowait(self._last)
        return self._queue

    def _detach(self, queue: asyncio.Queue) -> None:
        if self._queue is queue:
            self._queue = None


def _is_ip_or_localhost(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def origin_allowed(origin: str | None, host_header: str | None, allowed: set[str] | None) -> bool:
    """Explicit allow-list if given, else same origin over https on an IP literal or localhost.

    DNS names are refused by default because a hostile page could rebind one to the laptop.
    """
    if not origin:
        return False
    if allowed is not None:
        return origin in allowed
    if not host_header:
        return False
    parts = urlsplit(origin)
    if parts.scheme != "https" or parts.netloc != host_header:
        return False
    return _is_ip_or_localhost(parts.hostname or "")


def create_app(
    evidence_sink: EvidenceSink,
    sample_sink: SampleSink,
    token: str,
    clock: Callable[[], float],
    *,
    hmi: PhoneHmi | None = None,
    allowed_origins: Iterable[str] | None = None,
    auth_timeout_s: float = AUTH_TIMEOUT_S,
    idle_timeout_s: float = IDLE_TIMEOUT_S,
    heartbeat_s: float = HEARTBEAT_S,
    rate_per_s: float = RATE_PER_S,
    burst: int = BURST,
    max_message_bytes: int = MAX_MESSAGE_BYTES,
) -> FastAPI:
    if len(token) < 22:
        raise ValueError("pairing token must carry at least 128 bits")
    token_bytes = token.encode()
    origins = set(allowed_origins) if allowed_origins is not None else None
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hmi = hmi or PhoneHmi()
    app.state.stats = stats = Stats()
    pending = {"n": 0}
    files = {name: (STATIC_DIR / name).read_bytes() for name in STATIC_FILES}
    index = (STATIC_DIR / "index.html").read_bytes()

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response

    @app.get("/")
    async def page() -> Response:
        return Response(index, media_type="text/html; charset=utf-8")

    @app.get("/static/{name}")
    async def static(name: str) -> Response:
        if name not in files:
            return Response(status_code=404)
        return Response(files[name], media_type=STATIC_FILES[name])

    def refuse(reason: str) -> None:
        stats.refused[reason] += 1
        log.warning("phone connection refused: %s", reason)

    def reject(reason: str) -> None:
        stats.rejected[reason] += 1
        log.info("phone message rejected: %s", reason)

    async def receive_hello(ws: WebSocket) -> str | None:
        """Return None if paired, else the refusal reason."""
        try:
            message = await asyncio.wait_for(ws.receive(), timeout=auth_timeout_s)
        except TimeoutError:
            return "auth_timeout"
        text = message.get("text")
        if text is None or len(text) > schema.MAX_TOKEN_CHARS + 64:
            return "bad_hello"
        try:
            hello = schema.parse_hello(text)
        except ValidationError:
            return "bad_hello"
        if not hmac.compare_digest(hello.token.encode(), token_bytes):
            return "bad_token"
        return None

    def handle(text: str) -> None:
        if len(text.encode()) > max_message_bytes:
            return reject("oversize")
        try:
            message = schema.parse(text)
        except ValidationError:
            return reject("schema")
        now = clock()
        try:
            if isinstance(message, schema.Ppg):
                batch = SampleBatch("ppg", message.fs, now - (len(message.red) - 1) / message.fs,
                                    {"red": tuple(message.red)})
                sample_sink.put_samples(batch)
            elif isinstance(message, schema.Imu):
                channels = message.channels()
                sample_sink.put_samples(
                    SampleBatch("imu", message.fs, now - (len(message.ax) - 1) / message.fs,
                                channels)
                )
            elif isinstance(message, schema.Response):
                if not app.state.hmi.take_response(message.challenge_id):
                    return reject("stale_challenge")
                evidence_sink.put(
                    Evidence(Family.RESPONSIVENESS, "phone-button", now, score=0.0, sqi=1.0,
                             hint=Hint.RESPONDED)
                )
            elif isinstance(message, schema.VoiceResponse):
                refused = app.state.hmi.take_voice(message.challenge_id, message.digit, now)
                if refused is not None:
                    return reject(refused)
                evidence_sink.put(
                    Evidence(Family.RESPONSIVENESS, "phone-voice", now, score=0.0, sqi=1.0,
                             hint=Hint.RESPONDED)
                )
            else:  # Ping: keeps the link alive, nothing to do
                return None
        except ValueError:
            return reject("schema")
        except Exception:
            log.exception("sink failed on a phone message")
            return reject("sink_error")
        stats.accepted[message.type] += 1
        return None

    async def writer(ws: WebSocket, queue: asyncio.Queue) -> None:
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
            except TimeoutError:
                message = {"type": "hb"}
            await ws.send_text(json.dumps(message))

    @app.websocket("/ws")
    async def phone_socket(ws: WebSocket) -> None:
        if not origin_allowed(ws.headers.get("origin"), ws.headers.get("host"), origins):
            refuse("origin")
            await ws.close(code=CLOSE_POLICY)
            return
        if pending["n"] >= MAX_PENDING:
            refuse("pending")
            await ws.close(code=CLOSE_POLICY)
            return
        pending["n"] += 1
        try:
            await ws.accept()
            reason = await receive_hello(ws)
        except WebSocketDisconnect:
            return
        finally:
            pending["n"] -= 1
        if reason is not None:
            refuse(reason)
            await ws.close(code=CLOSE_POLICY)
            return
        hmi_sink: PhoneHmi = app.state.hmi
        if hmi_sink.connected:
            refuse("busy")
            await ws.close(code=CLOSE_BUSY)
            return
        queue = hmi_sink._attach()  # no await since the check above: the slot is ours
        bucket = _Bucket(rate_per_s, burst, clock)
        task = None
        try:
            await ws.send_text(json.dumps({"type": "paired"}))
            task = asyncio.create_task(writer(ws, queue))
            while True:
                try:
                    message = await asyncio.wait_for(ws.receive(), timeout=idle_timeout_s)
                except TimeoutError:
                    refuse("idle")
                    await ws.close(code=CLOSE_GOING_AWAY)
                    return
                if message["type"] == "websocket.disconnect":
                    return
                if not bucket.take():
                    reject("rate")
                    continue
                text = message.get("text")
                if text is None:
                    reject("binary")
                    continue
                handle(text)
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            hmi_sink._detach(queue)
            if task is not None:
                task.cancel()

    return app
