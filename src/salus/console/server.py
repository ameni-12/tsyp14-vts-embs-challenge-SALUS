"""The demo console server: 127.0.0.1 only, never the LAN.

It can start a medical event and move the car, so every request must come from the laptop
itself: the server binds to 127.0.0.1, refuses any Host header but its own loopback name (a
DNS-rebound name cannot reach it), and refuses a state-changing POST unless its Origin is the
console's own page (a page from another site cannot press its buttons) and its body is JSON.
The car is driven server-side through its loopback controls (127.0.0.1:8442), which refuse
any request that carries an Origin header, so the browser never talks to the car directly.

The phone link is untouched: the console reads whether a phone is paired and shows the pairing
QR code (hidden until asked for, since it carries the pairing token) and nothing else.
"""

import asyncio
import io
import json
import logging
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import segno
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from salus.protocol.interfaces import HmiEvent

if TYPE_CHECKING:  # the preview needs OpenCV, imported only when there is a webcam
    from salus.console.preview import CameraPreview

log = logging.getLogger(__name__)

DEFAULT_CONSOLE_PORT = 8446  # 8444 phone page, 8445 assistant
CONSOLE_HOST = "127.0.0.1"  # not configurable: the console controls the demo
PSAP_URL = "http://127.0.0.1:8443/"
CAR_URL = "http://127.0.0.1:8442"
LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1"})
TIMELINE_LEN = 40
EVENT_PERIOD_S = 0.5
FRAME_POLL_S = 0.05  # twice the preview's frame rate
CAR_POLL_S = 1.0
MAX_STREAMS = 6  # open SSE + MJPEG streams together
MAX_DRIVE_KMH = 130.0
STATIC_DIR = Path(__file__).parent / "static"
STATIC_FILES = {
    "console.js": "text/javascript; charset=utf-8",
    "console.css": "text/css; charset=utf-8",
}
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
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}


def hold_throttle_pct(kmh: float) -> int:
    """Accelerator that holds `kmh` against the vehicle model's drag (72 km/h -> 13 %)."""
    from salus.vehicle.vehicle_model import DRAG_PER_S, MAX_ACCEL_MS2

    return min(100, round(100 * DRAG_PER_S * (kmh / 3.6) / MAX_ACCEL_MS2))


class StoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    story: str = Field(pattern="^(normal|cardiac|seizure)$")


class DriveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kmh: float = Field(ge=0.0, le=MAX_DRIVE_KMH, allow_inf_nan=False)


class CarLink:
    """The car's driver controls, on loopback, as the presenter's hands and feet."""

    def __init__(self, base_url: str = CAR_URL, transport: httpx.AsyncBaseTransport | None = None,
                 timeout_s: float = 1.0) -> None:
        self._client = httpx.AsyncClient(base_url=base_url, transport=transport,
                                         timeout=timeout_s, trust_env=False)

    async def state(self) -> dict | None:
        try:
            response = await self._client.get("/state")
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            return None

    async def post(self, path: str, body: dict | None = None) -> httpx.Response:
        return await self._client.post(path, json=body)

    async def aclose(self) -> None:
        await self._client.aclose()


class ConsoleHub:
    """HmiSink that keeps the state timeline, plus everything the page shows."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.start = clock()
        self.timeline: deque[dict] = deque(maxlen=TIMELINE_LEN)
        self.dms = self.readings = self.feeder = self.phone = None
        self.preview: CameraPreview | None = None
        self.webcam = False
        self.pairing_url: str | None = None
        self.car: dict | None = None
        self.closing = False
        self.server: uvicorn.Server | None = None  # its shutdown also ends the live streams

    @property
    def stopping(self) -> bool:
        return self.closing or bool(self.server is not None and self.server.should_exit)

    async def publish(self, event: HmiEvent) -> None:
        detail = []
        if event.challenge_id is not None:
            detail.append(f"prompt #{event.challenge_id}")
        if event.first_aid is not None:
            detail.append(f"first aid {event.first_aid.name}")
        if event.lost_sensor is not None:
            detail.append(f"lost {event.lost_sensor}")
        self.timeline.append({"t": round(self._clock() - self.start, 1),
                              "state": event.state.name, "detail": ", ".join(detail)})

    def snapshot(self) -> dict:
        now = self._clock()
        out: dict = {"t": round(now - self.start, 1), "timeline": list(self.timeline),
                     "state": self.timeline[-1]["state"] if self.timeline else None,
                     "families": {}, "decision": None, "car": self.car,
                     "phone": {"enabled": self.phone is not None,
                               "paired": bool(self.phone is not None and self.phone.connected)},
                     "webcam": {"enabled": self.webcam,
                                "summary": self.preview.summary if self.preview else None},
                     "readings": {}, "readings_line": "no live readings", "demo": None}
        if self.dms is not None:
            out["state"] = self.dms.machine.state.name
            decision = self.dms.decision
            out["decision"] = {"score": round(decision.score, 2), "triggered": decision.triggered,
                               "event_class": decision.event_class.name}
            out["families"] = {family.name: {"score": round(s.score, 2),
                                             "quality": round(s.quality, 2), "fired": s.fired}
                               for family, s in decision.families.items()}
        if self.readings is not None:
            out["readings"] = self.readings.snapshot()
            out["readings_line"] = self.readings.line()
        if self.feeder is not None:
            out["demo"] = self.feeder.status(now)
        return out


def _qr_svg(url: str) -> bytes:
    buffer = io.BytesIO()
    segno.make(url, error="m").save(buffer, kind="svg", scale=6, border=2)
    return buffer.getvalue()


def create_console_app(hub: ConsoleHub, *, port: int = DEFAULT_CONSOLE_PORT,
                       car: CarLink | None = None,
                       loopback_clients: frozenset[str] = LOOPBACK_CLIENTS) -> FastAPI:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{host}" for host in hosts}
    car = car or CarLink()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub, app.state.car = hub, car
    files = {name: (STATIC_DIR / name).read_bytes() for name in STATIC_FILES}
    index = (STATIC_DIR / "index.html").read_bytes()
    qr = _qr_svg(hub.pairing_url) if hub.pairing_url else None
    story_lock = asyncio.Lock()
    streams = {"n": 0}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        client = request.client.host if request.client else ""
        if client not in loopback_clients or request.headers.get("host") not in hosts:
            response = Response(status_code=403)
        elif request.method != "GET" and not _same_origin(request, origins):
            log.warning("console: refused a %s from origin %r", request.method,
                        request.headers.get("origin"))
            response = JSONResponse({"error": "cross-origin request refused"}, status_code=403)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response

    async def body_of(request: Request, model):
        try:
            return model.model_validate(json.loads(await request.body() or b"{}"))
        except (ValueError, ValidationError):
            return None

    @app.get("/")
    async def page() -> Response:
        return Response(index, media_type="text/html; charset=utf-8")

    @app.get("/static/{name}")
    async def static(name: str) -> Response:
        if name not in files:
            return Response(status_code=404)
        return Response(files[name], media_type=STATIC_FILES[name])

    @app.get("/api/state")
    async def state() -> dict:
        hub.car = await car.state()
        return hub.snapshot()

    @app.get("/api/pairing.svg")
    async def pairing() -> Response:
        if qr is None:
            return Response(status_code=404)
        return Response(qr, media_type="image/svg+xml")

    def stream(gen, media_type: str) -> Response:
        if streams["n"] >= MAX_STREAMS:
            return Response(status_code=429)
        streams["n"] += 1

        async def counted():
            try:
                async for chunk in gen:
                    yield chunk
            finally:
                streams["n"] -= 1

        return StreamingResponse(counted(), media_type=media_type,
                                 headers={"x-accel-buffering": "no"})

    async def events():
        last_car = -CAR_POLL_S
        while True:
            if time.monotonic() - last_car >= CAR_POLL_S:
                last_car = time.monotonic()
                hub.car = await car.state()
            yield f"data: {json.dumps(hub.snapshot())}\n\n".encode()
            if hub.stopping:
                return
            await asyncio.sleep(EVENT_PERIOD_S)

    @app.get("/api/events")
    async def sse() -> Response:
        return stream(events(), "text/event-stream")

    async def frames(preview: "CameraPreview"):
        seen = -1
        while not hub.stopping or seen < 0:
            seq, jpeg = preview.latest()
            if jpeg is not None and seq != seen:
                seen = seq
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
            elif hub.stopping:
                return
            await asyncio.sleep(FRAME_POLL_S)

    @app.get("/api/camera.mjpg")
    async def camera() -> Response:
        if hub.preview is None:
            return Response(status_code=404)
        return stream(frames(hub.preview), "multipart/x-mixed-replace; boundary=frame")

    @app.post("/api/story")
    async def story(request: Request) -> Response:
        body = await body_of(request, StoryIn)
        if body is None:
            return JSONResponse({"error": "story must be normal, cardiac or seizure"}, 422)
        if hub.feeder is None:
            return JSONResponse({"error": "no demo running"}, 409)
        async with story_lock:  # one retelling at a time
            try:
                await hub.feeder.retell(body.story)
            except (ValueError, RuntimeError) as exc:
                return JSONResponse({"error": str(exc)}, 409)
        return JSONResponse(hub.feeder.status())

    async def to_car(*calls: tuple[str, dict | None]) -> Response:
        try:
            for path, payload in calls:
                response = await car.post(path, payload)
                if response.status_code != 200:
                    detail = response.json().get("detail") if response.content else None
                    return JSONResponse({"error": detail or f"car said {response.status_code}"},
                                        409)
        except (httpx.HTTPError, ValueError):
            return JSONResponse({"error": "car not reachable: start python -m salus.vehicle"},
                                502)
        hub.car = response.json()
        return JSONResponse(hub.car)

    @app.post("/api/car/drive")
    async def drive(request: Request) -> Response:
        body = await body_of(request, DriveIn)
        if body is None:
            return JSONResponse({"error": f"kmh must be 0..{MAX_DRIVE_KMH:g}"}, 422)
        return await to_car(("/speed", {"kmh": body.kmh}),
                            ("/pedals", {"accel_pct": hold_throttle_pct(body.kmh),
                                         "brake_pct": 0}))

    @app.post("/api/car/cancel")
    async def cancel() -> Response:
        return await to_car(("/cancel", None))

    return app


def _same_origin(request: Request, origins: set[str]) -> bool:
    """CSRF guard: the console's own page, with a JSON body (a plain form cannot send one)."""
    if request.headers.get("origin") not in origins:
        return False
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return False
    return request.headers.get("content-type", "").split(";")[0].strip() == "application/json"


def make_console_server(app: FastAPI, port: int) -> uvicorn.Server:
    return uvicorn.Server(uvicorn.Config(
        app, host=CONSOLE_HOST, port=port, access_log=False, log_level="warning",
        server_header=False, timeout_graceful_shutdown=1))
