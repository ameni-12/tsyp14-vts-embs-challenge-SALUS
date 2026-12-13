"""The dispatcher dashboard of the mock emergency centre: JSON feed, live stream, status workflow."""

import base64
import json

import httpx
import pytest
from vehicle_fakes import FakeClock

from salus.protocol.ids import PSAP_PATH, EventClass, Family
from salus.protocol.sealed import EmergencyInfo, seal
from salus.vehicle.psap import create_app

PSAP_KEY = bytes(range(32))
ORIGIN = "http://127.0.0.1:8443"
INFO = EmergencyInfo(
    event_class=EventClass.C1_CARDIAC, confidence_pct=87,
    families=frozenset({Family.CARDIAC, Family.RESPONSIVENESS}), unix_time=1_797_000_000,
    lat_deg=36.80650, lon_deg=10.18150, speed_kmh=0, event_id=4242, occupants=1,
    breaths_per_min=0)


def b64(blob: bytes) -> dict:
    return {"blob_b64": base64.b64encode(blob).decode()}


class Wall:
    def __init__(self) -> None:
        self.t = INFO.unix_time + 5.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def psap():
    wall = Wall()
    app = create_app(PSAP_KEY, clock=FakeClock(), wall_clock=wall, stream_max_s=0.0)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50001))
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        client.wall = wall
        yield client


async def report(psap, info=INFO) -> None:
    assert (await psap.post(PSAP_PATH, json=b64(seal(PSAP_KEY, info)))).status_code == 201


async def act(psap, incident_id, status, operator="Amira", origin=ORIGIN, **extra):
    headers = {"origin": origin} if origin else {}
    return await psap.post(f"/api/incidents/{incident_id}/status",
                           json={"status": status, "operator": operator, **extra},
                           headers=headers)


async def feed(psap) -> dict:
    response = await psap.get("/api/incidents")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    return response.json()


async def test_feed_is_empty_before_any_report(psap):
    doc = await feed(psap)
    assert doc["incidents"] == []
    assert doc["kpis"]["open"] == 0
    assert doc["kpis"]["rejected"] == 0


async def test_feed_lists_an_opened_report_with_its_guidance(psap):
    await report(psap)
    (incident,) = (await feed(psap))["incidents"]
    assert incident["status"] == "new"
    assert incident["class"] == "C1_CARDIAC"
    assert incident["confidence_pct"] == 87
    assert incident["families"] == ["CARDIAC", "RESPONSIVENESS"]
    assert incident["lat_deg"] == pytest.approx(36.8065)
    assert incident["vitals"]["breathing"] == "no breathing"
    assert "CPR" in " ".join(incident["guidance"]["first_aid"])
    assert incident["guidance"]["meaning"]
    assert incident["received_unix"] == pytest.approx(INFO.unix_time + 5)


@pytest.mark.parametrize(("event_class", "words"), [
    (EventClass.C2_SEIZURE, ("restrain", "Time")),
    (EventClass.C3_UNCERTAIN, ("respon",)),
])
async def test_each_class_gets_its_own_first_aid(psap, event_class, words):
    await report(psap, EmergencyInfo(**{**INFO.__dict__, "event_class": event_class}))
    (incident,) = (await feed(psap))["incidents"]
    text = " ".join(incident["guidance"]["first_aid"])
    for word in words:
        assert word in text


async def test_newest_incident_comes_first(psap):
    await report(psap)
    await report(psap, EmergencyInfo(**{**INFO.__dict__, "event_id": 7,
                                        "event_class": EventClass.C2_SEIZURE}))
    classes = [i["class"] for i in (await feed(psap))["incidents"]]
    assert classes == ["C2_SEIZURE", "C1_CARDIAC"]


async def test_status_moves_forward_and_logs_the_operator(psap):
    await report(psap)
    (incident,) = (await feed(psap))["incidents"]
    psap.wall.t += 12
    response = await act(psap, incident["id"], "acknowledged")
    assert response.status_code == 200
    assert response.json()["status"] == "acknowledged"
    psap.wall.t += 30
    assert (await act(psap, incident["id"], "dispatched", operator="Karim")).status_code == 200
    assert (await act(psap, incident["id"], "resolved")).status_code == 200
    (incident,) = (await feed(psap))["incidents"]
    assert incident["status"] == "resolved"
    assert [(e["operator"], e["status"]) for e in incident["log"]] == [
        ("Amira", "acknowledged"), ("Karim", "dispatched"), ("Amira", "resolved")]
    kpis = (await feed(psap))["kpis"]
    assert kpis["open"] == 0
    assert kpis["mean_ack_s"] == pytest.approx(12)


async def test_a_second_acknowledge_is_a_conflict(psap):
    await report(psap)
    (incident,) = (await feed(psap))["incidents"]
    assert (await act(psap, incident["id"], "acknowledged")).status_code == 200
    again = await act(psap, incident["id"], "acknowledged", operator="Karim")
    assert again.status_code == 409


async def test_an_open_incident_can_be_closed_without_a_unit(psap):
    await report(psap)
    (incident,) = (await feed(psap))["incidents"]
    assert (await act(psap, incident["id"], "resolved")).status_code == 200
    assert (await act(psap, incident["id"], "acknowledged")).status_code == 409


async def test_unknown_incident_is_404(psap):
    assert (await act(psap, 999, "acknowledged")).status_code == 404


@pytest.mark.parametrize("origin", [None, "http://evil.example", "http://127.0.0.1:9999", "null"])
async def test_actions_from_another_origin_are_refused(psap, origin):
    await report(psap)
    (incident,) = (await feed(psap))["incidents"]
    response = await act(psap, incident["id"], "acknowledged", origin=origin)
    assert response.status_code == 403
    assert (await feed(psap))["incidents"][0]["status"] == "new"


@pytest.mark.parametrize("body", [
    {"status": "acknowledged"},
    {"status": "acknowledged", "operator": ""},
    {"status": "acknowledged", "operator": "x" * 41},
    {"status": "acknowledged", "operator": "<script>"},
    {"status": "teleported", "operator": "Amira"},
    {"status": "acknowledged", "operator": "Amira", "extra": 1},
    {"status": 3, "operator": "Amira"},
    [],
])
async def test_malformed_actions_are_400(psap, body):
    await report(psap)
    (incident,) = (await feed(psap))["incidents"]
    response = await psap.post(f"/api/incidents/{incident['id']}/status", json=body,
                               headers={"origin": ORIGIN})
    assert response.status_code == 400


async def test_action_must_be_json(psap):
    await report(psap)
    (incident,) = (await feed(psap))["incidents"]
    response = await psap.post(f"/api/incidents/{incident['id']}/status",
                               content=b"status=acknowledged&operator=Amira",
                               headers={"origin": ORIGIN,
                                        "content-type": "application/x-www-form-urlencoded"})
    assert response.status_code == 415


async def test_rejected_reports_are_counted_without_details(psap):
    await psap.post(PSAP_PATH, json={})
    blob = bytearray(seal(PSAP_KEY, INFO))
    blob[20] ^= 1
    await psap.post(PSAP_PATH, json=b64(bytes(blob)))
    doc = await feed(psap)
    assert doc["kpis"]["rejected"] == 2
    assert doc["incidents"] == []


async def test_kpis_count_open_incidents_by_class(psap):
    await report(psap)
    await report(psap, EmergencyInfo(**{**INFO.__dict__, "event_id": 2,
                                        "event_class": EventClass.C2_SEIZURE}))
    await report(psap, EmergencyInfo(**{**INFO.__dict__, "event_id": 3}))
    kpis = (await feed(psap))["kpis"]
    assert kpis["open"] == 3
    assert kpis["by_class"] == {"C1_CARDIAC": 2, "C2_SEIZURE": 1, "C3_UNCERTAIN": 0}
    assert kpis["mean_ack_s"] is None


async def test_live_stream_sends_a_snapshot(psap):
    await report(psap)
    response = await psap.get("/api/stream")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    data = [line[5:] for line in response.text.splitlines() if line.startswith("data:")]
    snapshot = json.loads(data[0])
    assert snapshot["incidents"][0]["class"] == "C1_CARDIAC"


async def test_dashboard_assets_are_served_locally(psap):
    page = await psap.get("/")
    assert '<script src="/static/psap.js"' in page.text
    assert '<link rel="stylesheet" href="/static/psap.css"' in page.text
    for path, kind in (("/static/psap.js", "javascript"), ("/static/psap.css", "text/css")):
        asset = await psap.get(path)
        assert asset.status_code == 200
        assert kind in asset.headers["content-type"]
    assert (await psap.get("/static/../psap.py")).status_code == 404
    assert (await psap.get("/static/nope.js")).status_code == 404


async def test_csp_allows_only_own_scripts_styles_and_connections(psap):
    csp = (await psap.get("/")).headers["content-security-policy"]
    assert "default-src 'none'" in csp
    for directive in ("script-src 'self'", "style-src 'self'", "connect-src 'self'",
                      "frame-ancestors 'none'"):
        assert directive in csp
    assert "unsafe" not in csp
    assert "http" not in csp


async def test_page_shows_first_aid_hint_and_not_a_diagnosis_note(psap):
    await report(psap)
    page = (await psap.get("/")).text
    assert "no breathing" in page
    assert "not a diagnosis" in page
    assert page.count("C1_CARDIAC") == 1
