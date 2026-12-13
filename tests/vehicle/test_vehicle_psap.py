"""The mock emergency centre: opens sealed reports, lists them, tells a bad sender nothing."""

import base64
import json

import httpx
import pytest
from vehicle_fakes import FakeClock

from salus.protocol.ids import PSAP_PATH, SEALED_LEN, EventClass, Family
from salus.protocol.sealed import EmergencyInfo, seal
from salus.vehicle.psap import MAX_REPORTS, create_app, listen_address

PSAP_KEY = bytes(range(32))
INFO = EmergencyInfo(
    event_class=EventClass.C1_CARDIAC, confidence_pct=87,
    families=frozenset({Family.CARDIAC, Family.RESPONSIVENESS}), unix_time=1_797_000_000,
    lat_deg=36.80650, lon_deg=10.18150, speed_kmh=0, event_id=4242, occupants=1)


def b64(blob: bytes) -> dict:
    return {"blob_b64": base64.b64encode(blob).decode()}


def http(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50001))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8443")


@pytest.fixture
async def psap():
    clock = FakeClock()
    app = create_app(PSAP_KEY, clock=clock, wall_clock=lambda: INFO.unix_time + 5)
    async with http(app) as client:
        client.clock = clock
        yield client


async def test_sealed_report_is_opened_and_listed(psap):
    response = await psap.post(PSAP_PATH, json=b64(seal(PSAP_KEY, INFO)))
    assert response.status_code == 201
    page = await psap.get("/")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    for expected in ("C1_CARDIAC", "87", "CARDIAC", "RESPONSIVENESS", "36.8065", "10.1815", "4242"):
        assert expected in page.text


async def test_page_says_so_when_there_are_no_reports(psap):
    page = await psap.get("/")
    assert page.status_code == 200
    assert "No reports" in page.text


async def test_tampered_blob_is_refused_with_a_bare_400(psap):
    blob = bytearray(seal(PSAP_KEY, INFO))
    blob[20] ^= 0x01
    response = await psap.post(PSAP_PATH, json=b64(bytes(blob)))
    assert response.status_code == 400
    assert response.content == b""
    assert "C1_CARDIAC" not in (await psap.get("/")).text


@pytest.mark.parametrize("position", [0, 11, 12, 31, 32, 47])
async def test_any_flipped_byte_is_refused(psap, position):
    blob = bytearray(seal(PSAP_KEY, INFO))
    blob[position] ^= 0x80
    assert (await psap.post(PSAP_PATH, json=b64(bytes(blob)))).status_code == 400
    assert "No reports" in (await psap.get("/")).text


async def test_report_sealed_under_another_key_is_refused(psap):
    response = await psap.post(PSAP_PATH, json=b64(seal(bytes(32), INFO)))
    assert (response.status_code, response.content) == (400, b"")


BAD_BODIES = [
    b64(bytes(SEALED_LEN - 1)),
    b64(bytes(SEALED_LEN + 1)),
    b64(b""),
    {"blob_b64": "not base64!!"},
    {"blob_b64": base64.b64encode(bytes(SEALED_LEN)).decode() + "\n"},
    {"blob_b64": 12345},
    {"blob_b64": None},
    {"blob": base64.b64encode(bytes(SEALED_LEN)).decode()},
    {},
    [],
    "text",
]


@pytest.mark.parametrize("body", BAD_BODIES)
async def test_malformed_requests_get_the_same_bare_400(psap, body):
    response = await psap.post(PSAP_PATH, json=body)
    assert (response.status_code, response.content) == (400, b"")


@pytest.mark.parametrize("raw", [b"", b"{", b"\xff\xfe", b"[" * 5000, b"x" * 100_000])
async def test_bodies_that_are_not_small_json_get_the_same_bare_400(psap, raw):
    response = await psap.post(PSAP_PATH, content=raw,
                               headers={"content-type": "application/json"})
    assert (response.status_code, response.content) == (400, b"")


async def test_valid_report_with_anything_extra_around_it_is_refused(psap):
    good = b64(seal(PSAP_KEY, INFO))
    with_extra_field = await psap.post(PSAP_PATH, json={**good, "extra": 1})
    assert (with_extra_field.status_code, with_extra_field.content) == (400, b"")
    padded = json.dumps(good).encode() + b" " * 2000  # valid JSON, but over the size cap
    oversized = await psap.post(PSAP_PATH, content=padded,
                                headers={"content-type": "application/json"})
    assert (oversized.status_code, oversized.content) == (400, b"")
    assert "No reports" in (await psap.get("/")).text


async def test_refusal_does_not_reveal_why(psap):
    """Wrong length, bad base64 and a failed tag must be indistinguishable to the sender."""
    tampered = bytearray(seal(PSAP_KEY, INFO))
    tampered[-1] ^= 1
    answers = set()
    for body in (b64(bytes(tampered)), b64(bytes(10)), {"blob_b64": "@@@"}, {}):
        response = await psap.post(PSAP_PATH, json=body)
        answers.add((response.status_code, response.content,
                     response.headers.get("content-type")))
    assert len(answers) == 1


async def test_same_report_posted_twice_is_listed_once(psap):
    blob = seal(PSAP_KEY, INFO)
    assert (await psap.post(PSAP_PATH, json=b64(blob))).status_code == 201
    assert (await psap.post(PSAP_PATH, json=b64(blob))).status_code == 200
    assert (await psap.get("/")).text.count("C1_CARDIAC") == 1


async def test_reports_are_kept_in_memory_up_to_a_bound(psap):
    for event_id in range(MAX_REPORTS + 5):
        psap.clock.advance(1.0)
        info = EmergencyInfo(EventClass.C3_UNCERTAIN, 50, frozenset(), 1_797_000_000, 0.0, 0.0,
                             0, event_id)
        assert (await psap.post(PSAP_PATH, json=b64(seal(PSAP_KEY, info)))).status_code == 201
    page = (await psap.get("/")).text
    assert page.count("C3_UNCERTAIN") == MAX_REPORTS


async def test_flood_of_posts_is_slowed_down(psap):
    statuses = [(await psap.post(PSAP_PATH, json={})).status_code for _ in range(100)]
    assert statuses[0] == 400
    assert statuses[-1] == 429
    psap.clock.advance(2.0)
    assert (await psap.post(PSAP_PATH, json=b64(seal(PSAP_KEY, INFO)))).status_code == 201


async def test_responses_carry_defensive_headers(psap):
    page = await psap.get("/")
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in page.headers["content-security-policy"]


async def test_no_api_documentation_is_served(psap):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await psap.get(path)).status_code == 404


def test_emergency_centre_needs_the_32_byte_key():
    with pytest.raises(ValueError):
        create_app(bytes(16))


def test_listen_address_follows_the_configured_url(monkeypatch):
    monkeypatch.delenv("SALUS_PSAP_URL", raising=False)
    monkeypatch.delenv("SALUS_PSAP_BIND", raising=False)
    assert listen_address() == ("127.0.0.1", 8443)
    monkeypatch.setenv("SALUS_PSAP_URL", "http://127.0.0.1:9911")
    assert listen_address() == ("127.0.0.1", 9911)


@pytest.mark.parametrize(("age_s", "status"), [(0, 201), (590, 201), (-100, 201),
                                               (601, 400), (86_400, 400), (-121, 400)])
async def test_report_is_accepted_only_close_to_the_time_it_was_made(age_s, status):
    """A captured report replayed later (for instance after the centre restarted) is refused."""
    app = create_app(PSAP_KEY, clock=FakeClock(), wall_clock=lambda: INFO.unix_time + age_s)
    async with http(app) as client:
        response = await client.post(PSAP_PATH, json=b64(seal(PSAP_KEY, INFO)))
        assert (response.status_code, response.content) == (status, b"")
        assert ("C1_CARDIAC" in (await client.get("/")).text) == (status == 201)


async def test_readings_at_the_stop_are_shown_and_simulated_ones_are_marked(psap):
    vitals = {"pulse_bpm": 0, "pulse_irregular_pct": 255, "ecg_bpm": 0,
              "ecg_ventricular_pct": 33, "vitals_simulated": True}
    info = EmergencyInfo(**{**INFO.__dict__, **vitals})
    assert (await psap.post(PSAP_PATH, json=b64(seal(PSAP_KEY, info)))).status_code == 201
    page = (await psap.get("/")).text
    for expected in ("no pulse measured", "ECG no beats", "ventricular beats 33 %",
                     "SIMULATED (demo)", "not a diagnosis"):
        assert expected in page


async def test_ecg_rhythm_and_breathing_are_shown(psap):
    from salus.protocol.sealed import EcgRhythm

    info = EmergencyInfo(**{**INFO.__dict__, "ecg_rhythm": EcgRhythm.FREQUENT_VENTRICULAR,
                            "breaths_per_min": 9})
    assert (await psap.post(PSAP_PATH, json=b64(seal(PSAP_KEY, info)))).status_code == 201
    page = (await psap.get("/")).text
    for expected in ("ECG model: frequent ventricular beats", "breathing 9 /min"):
        assert expected in page


async def test_stopped_breathing_is_shown_and_a_missing_belt_is_not(psap):
    stopped = EmergencyInfo(**{**INFO.__dict__, "breaths_per_min": 0})
    assert (await psap.post(PSAP_PATH, json=b64(seal(PSAP_KEY, stopped)))).status_code == 201
    assert "no breathing" in (await psap.get("/")).text
