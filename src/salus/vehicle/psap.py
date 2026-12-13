"""The mock emergency centre (PSAP) and its dispatcher console.

It holds the 32-byte psap.key and is the only party besides the DMS that can open the sealed
report, so it is the only place where the medical event class is ever shown. A blob that does
not open gets a bare 400: the sender learns nothing about why.

Run it with:  python -m salus.vehicle.psap     then open http://127.0.0.1:8443/

Design note (proportionate on purpose: one process, one event loop, memory only)
-------------------------------------------------------------------------------
Vehicles (machine contract, unchanged)
    POST PSAP_PATH  {"blob_b64": ...}   201 new, 200 repeat, 400 bad/forged/replayed (bare),
                                        429 flood. Rejections are only counted (KPI).
Dispatchers (browser contract, same origin only)
    GET  /                       server-rendered board (works with scripts off)
    GET  /static/psap.{js,css}   fixed allow-list, read once at start-up
    GET  /api/incidents          JSON snapshot: incidents newest first + KPIs (<= 50 items,
                                 so no pagination)
    GET  /api/stream             Server-Sent Events: a full snapshot whenever the board's
                                 version changes, a keep-alive comment otherwise. Each stream
                                 ends after stream_max_s and the browser reconnects (bounded
                                 connection life, MAX_STREAMS cap -> 503). psap.js falls back
                                 to polling /api/incidents if SSE fails.
    POST /api/incidents/{id}/status  {"status": ..., "operator": ...}
                                 New -> Acknowledged -> Dispatched -> Resolved (an open incident
                                 may be resolved directly). 200 with the incident, 409 if
                                 someone else already moved it, 404 unknown, 400 malformed,
                                 415 not JSON, 403 when Origin is missing or not this host
                                 (CSRF), 429 flood. Transitions are naturally idempotent-safe:
                                 a retried step answers 409 instead of acting twice.
Users: several dispatchers watch the same board; each types a name that is stored in the
incident's action log. That is identification, not authentication: a real centre puts this
behind its SSO and audited accounts, on TLS. CSP stays strict: only 'self' scripts, styles
and connections, no CDN, no map tiles (the map is SVG drawn in psap.js).
"""

import asyncio
import base64
import binascii
import json
import os
import re
import time
from collections.abc import Callable
from importlib import resources
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from salus.protocol.ids import PSAP_PATH, SEALED_LEN
from salus.protocol.keys import PSAP_KEY_NAME, load_or_create_key, state_dir
from salus.protocol.sealed import SealError, open_sealed
from salus.vehicle import psap_views as views
from salus.vehicle.psap_store import MAX_REPORTS, Board, RateLimit, Status, TransitionError

__all__ = ["MAX_REPORTS", "create_app", "listen_address", "main"]

MAX_AGE_S = 600.0  # a report older than this is a replay, not an emergency
MAX_AHEAD_S = 120.0  # tolerated clock difference between vehicle and centre
MAX_BODY_BYTES = 1024
MAX_POSTS_PER_S = 20
MAX_ACTIONS_PER_S = 10
MAX_STREAMS = 32
STREAM_MAX_S = 60.0
STREAM_TICK_S = 0.5
KEEPALIVE_S = 15.0
DEFAULT_PORT = 8443
_B64_LEN = len(base64.b64encode(bytes(SEALED_LEN)))
_OPERATOR = re.compile(r"[^\W_](?:[\w .'-]{0,38}[^\W_])?")  # letters/digits, inner . ' - space
_HEADERS = {
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
}
_ASSETS = {"psap.js": "text/javascript; charset=utf-8", "psap.css": "text/css; charset=utf-8"}


def _decode(body: bytes | None) -> bytes | None:
    """The sealed blob from a request body, or None if the body is not exactly what is expected."""
    if body is None:
        return None
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or set(doc) != {"blob_b64"}:
        return None
    text = doc["blob_b64"]
    if not isinstance(text, str) or len(text) != _B64_LEN:
        return None
    try:
        blob = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    return blob if len(blob) == SEALED_LEN else None


async def _read_capped(request: Request) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


def _action(body: bytes | None) -> tuple[Status, str] | None:
    """(target status, operator name) from a dispatcher action body, or None if malformed."""
    if body is None:
        return None
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or set(doc) != {"status", "operator"}:
        return None
    status, operator = doc["status"], doc["operator"]
    if not isinstance(status, str) or not isinstance(operator, str):
        return None
    if status not in {s.value for s in Status} or status == Status.NEW:
        return None
    operator = operator.strip()
    if not _OPERATOR.fullmatch(operator):
        return None
    return Status(status), operator


def _same_origin(request: Request) -> bool:
    """The Origin header names this very host. Browsers always send it on a fetch() POST."""
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    return bool(origin and host) and origin == f"{request.url.scheme}://{host}"


def _load_assets() -> dict[str, bytes]:
    folder = resources.files("salus.vehicle").joinpath("psap_static")
    return {name: folder.joinpath(name).read_bytes() for name in _ASSETS}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def create_app(key: bytes, *, clock: Callable[[], float] = time.monotonic,
               wall_clock: Callable[[], float] = time.time,
               stream_max_s: float = STREAM_MAX_S) -> FastAPI:
    if len(key) != 32:
        raise ValueError("the emergency-centre key must be 32 bytes")
    app = FastAPI(title="SALUS mock emergency centre", docs_url=None, redoc_url=None,
                  openapi_url=None)
    board = Board(MAX_REPORTS)
    posts, actions = RateLimit(MAX_POSTS_PER_S), RateLimit(MAX_ACTIONS_PER_S)
    assets = _load_assets()
    streams = {"open": 0}

    @app.middleware("http")
    async def defensive_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(_HEADERS)
        return response

    @app.post(PSAP_PATH)
    async def receive(request: Request) -> Response:
        if posts.exceeded(clock()):
            return Response(status_code=429)
        blob = _decode(await _read_capped(request))
        if blob is None:
            board.reject()
            return Response(status_code=400)
        if blob in board:
            return Response(status_code=200)
        try:
            info = open_sealed(key, blob)
        except SealError:
            board.reject()
            return Response(status_code=400)  # same answer as a malformed body: no oracle
        received = wall_clock()
        if not -MAX_AHEAD_S <= received - info.unix_time <= MAX_AGE_S:
            board.reject()
            return Response(status_code=400)  # authentic but old: a recording played back
        board.add(blob, info, received)
        return Response(status_code=201)

    def snapshot() -> dict:
        return views.snapshot(board, wall_clock(), streams["open"])

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        return views.page(board)

    @app.get("/static/{name}")
    async def static(name: str) -> Response:
        if name not in assets:
            return Response(status_code=404)
        return Response(assets[name], media_type=_ASSETS[name])

    @app.get("/api/incidents")
    async def incidents() -> JSONResponse:
        return JSONResponse(snapshot())

    @app.get("/api/stream")
    async def stream(request: Request) -> Response:
        if streams["open"] >= MAX_STREAMS:
            return Response(status_code=503, headers={"retry-after": "5"})
        streams["open"] += 1
        board.version += 1  # the watcher count changed: let everyone see it

        async def events():
            try:
                yield "retry: 2000\n\n"
                sent, started, quiet = -1, clock(), clock()
                while True:
                    if board.version != sent:
                        sent = board.version
                        quiet = clock()
                        yield f"event: board\ndata: {json.dumps(snapshot())}\n\n"
                    elif clock() - quiet >= KEEPALIVE_S:
                        quiet = clock()
                        yield ": keep-alive\n\n"
                    if clock() - started >= stream_max_s or await request.is_disconnected():
                        return
                    await asyncio.sleep(STREAM_TICK_S)
            finally:
                streams["open"] -= 1
                board.version += 1

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"x-accel-buffering": "no"})

    @app.post("/api/incidents/{incident_id}/status")
    async def move(incident_id: int, request: Request) -> Response:
        if not _same_origin(request):
            return _error(403, "cross-origin request refused")
        if actions.exceeded(clock()):
            return _error(429, "too many actions, slow down")
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return _error(415, "send application/json")
        parsed = _action(await _read_capped(request))
        if parsed is None:
            return _error(400, "expected {status, operator}; operator: 1-40 letters")
        incident = board.get(incident_id)
        if incident is None:
            return _error(404, "no such incident")
        try:
            board.move(incident, *parsed, now=wall_clock())
        except TransitionError as exc:
            return _error(409, str(exc))
        return JSONResponse(views.incident_json(incident))

    return app


def listen_address() -> tuple[str, int]:
    """Bind host ($SALUS_PSAP_BIND, loopback by default) and the port of $SALUS_PSAP_URL."""
    url = urlsplit(os.environ.get("SALUS_PSAP_URL", f"http://127.0.0.1:{DEFAULT_PORT}"))
    return os.environ.get("SALUS_PSAP_BIND", "127.0.0.1"), url.port or DEFAULT_PORT


def main() -> None:
    key = load_or_create_key(state_dir() / PSAP_KEY_NAME, length=32)
    host, port = listen_address()
    uvicorn.run(create_app(key), host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
