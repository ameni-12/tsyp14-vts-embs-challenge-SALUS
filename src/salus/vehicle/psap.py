"""The mock emergency centre (PSAP).

It holds the 32-byte psap.key and is the only party besides the DMS that can open the sealed
report, so it is the only place where the medical event class is ever shown. Reports live in
memory. A blob that does not open gets a bare 400: the sender learns nothing about why.

Run it with:  python -m salus.vehicle.psap
"""

import base64
import binascii
import html
import json
import os
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse

from salus.protocol.ids import PSAP_PATH, SEALED_LEN
from salus.protocol.keys import PSAP_KEY_NAME, load_or_create_key, state_dir
from salus.protocol.sealed import NOT_MEASURED, EmergencyInfo, SealError, open_sealed

MAX_REPORTS = 50
MAX_AGE_S = 600.0  # a report older than this is a replay, not an emergency
MAX_AHEAD_S = 120.0  # tolerated clock difference between vehicle and centre
MAX_BODY_BYTES = 1024
MAX_POSTS_PER_S = 20
DEFAULT_PORT = 8443
_B64_LEN = len(base64.b64encode(bytes(SEALED_LEN)))
_HEADERS = {
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'",
    "referrer-policy": "no-referrer",
}


@dataclass(frozen=True)
class Report:
    received_unix: float
    info: EmergencyInfo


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


def _vitals(info) -> str:
    """Readings at the stop: pulse, the pulse model's irregular rhythm, ECG beats (if any)."""
    parts = [f"pulse {info.pulse_bpm} bpm" if info.pulse_bpm else "no pulse measured"]
    if info.pulse_irregular_pct != NOT_MEASURED:
        parts.append(f"irregular rhythm {info.pulse_irregular_pct} %")
    if info.ecg_bpm or info.ecg_ventricular_pct != NOT_MEASURED:
        ecg = f"ECG {info.ecg_bpm} bpm" if info.ecg_bpm else "ECG no beats"
        if info.ecg_ventricular_pct != NOT_MEASURED:
            ecg += f", ventricular beats {info.ecg_ventricular_pct} % (30 s)"
        parts.append(ecg)
    if info.vitals_simulated:
        parts.append("SIMULATED (demo)")
    return "; ".join(parts)


def _row(report: Report) -> str:
    info = report.info
    cells = [
        datetime.fromtimestamp(report.received_unix, UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        datetime.fromtimestamp(info.unix_time, UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        str(info.event_id),
        info.event_class.name,
        f"{info.confidence_pct} %",
        ", ".join(sorted(f.name for f in info.families)) or "-",
        f"{info.lat_deg:.5f}, {info.lon_deg:.5f}",
        f"{info.speed_kmh} km/h",
        str(info.occupants),
        _vitals(info),
    ]
    return "<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells) + "</tr>"


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="3">
<title>SALUS emergency centre (mock)</title>
<style>body{{font-family:sans-serif;margin:2em}}table{{border-collapse:collapse}}
td,th{{border:1px solid #999;padding:.3em .6em;text-align:left}}</style></head>
<body><h1>Emergency centre (mock)</h1>
<p>Reports received from vehicles, newest first. Kept in memory only.</p>
{body}
</body></html>
"""
_COLUMNS = ("Received", "Event time", "Event", "Class", "Confidence", "Families that fired",
            "Position", "Speed", "Occupants", "Readings at the stop (not a diagnosis)")


def create_app(key: bytes, *, clock: Callable[[], float] = time.monotonic,
               wall_clock: Callable[[], float] = time.time) -> FastAPI:
    if len(key) != 32:
        raise ValueError("the emergency-centre key must be 32 bytes")
    app = FastAPI(title="SALUS mock emergency centre", docs_url=None, redoc_url=None,
                  openapi_url=None)
    reports: OrderedDict[bytes, Report] = OrderedDict()  # keyed by blob: a repeat is not a new event
    recent_posts: deque[float] = deque()

    @app.middleware("http")
    async def defensive_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(_HEADERS)
        return response

    def too_many(now: float) -> bool:
        while recent_posts and now - recent_posts[0] >= 1.0:
            recent_posts.popleft()
        if len(recent_posts) >= MAX_POSTS_PER_S:
            return True
        recent_posts.append(now)
        return False

    @app.post(PSAP_PATH)
    async def receive(request: Request) -> Response:
        if too_many(clock()):
            return Response(status_code=429)
        blob = _decode(await _read_capped(request))
        if blob is None:
            return Response(status_code=400)
        if blob in reports:
            return Response(status_code=200)
        try:
            info = open_sealed(key, blob)
        except SealError:
            return Response(status_code=400)  # same answer as a malformed body: no oracle
        received = wall_clock()
        if not -MAX_AHEAD_S <= received - info.unix_time <= MAX_AGE_S:
            return Response(status_code=400)  # authentic but old: a recording played back
        reports[blob] = Report(received, info)
        while len(reports) > MAX_REPORTS:
            reports.popitem(last=False)
        return Response(status_code=201)

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        if not reports:
            return _PAGE.format(body="<p>No reports yet.</p>")
        head = "<tr>" + "".join(f"<th>{html.escape(c)}</th>" for c in _COLUMNS) + "</tr>"
        rows = "".join(_row(report) for report in reversed(reports.values()))
        return _PAGE.format(body=f"<table>{head}{rows}</table>")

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
