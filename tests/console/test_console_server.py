"""The demo console: loopback only, same-origin buttons, live story switching, car proxy."""

import json
import re
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from salus.app import build_parser, build_system
from salus.console.preview import CameraPreview
from salus.console.server import (
    CSP,
    DEFAULT_CONSOLE_PORT,
    CarLink,
    ConsoleHub,
    create_console_app,
    hold_throttle_pct,
)
from salus.protocol.ids import EventClass, Family, SystemState
from salus.protocol.interfaces import Evidence, Hint, HmiEvent
from salus.sensors.demo import DemoFeeder
from salus.sensors.face import FaceObservation
from salus.sensors.readings import Readings

BASE = f"http://127.0.0.1:{DEFAULT_CONSOLE_PORT}"
ORIGIN = {"origin": BASE}
STATIC = Path(__file__).parents[2] / "src/salus/console/static"


class FakeCar:
    """The car's loopback controls, as httpx.MockTransport."""

    def __init__(self, up=True):
        self.up, self.calls = up, []
        self.state = {"speed_kmh": 0.0, "accel_pct": 0, "brake_pct": 0}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused", request=request)
        assert "origin" not in request.headers  # the car refuses any request with an Origin
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if request.url.path == "/speed":
            self.state["speed_kmh"] = body["kmh"]
        elif request.url.path == "/pedals":
            self.state["accel_pct"] = body["accel_pct"]
        elif request.url.path == "/cancel":
            return httpx.Response(409, json={"detail": "cancel is the wired button"})
        return httpx.Response(200, json=self.state)


def _console(*, feeder=None, car=None, clients=frozenset({"testclient"}), **hub_fields):
    hub = ConsoleHub(clock=lambda: 10.0)
    hub.readings = Readings(lambda: 10.0)
    hub.feeder = feeder
    for name, value in hub_fields.items():
        setattr(hub, name, value)
    link = CarLink(transport=httpx.MockTransport(car or FakeCar()))
    app = create_console_app(hub, car=link, loopback_clients=clients)
    return hub, TestClient(app, base_url=BASE)


@pytest.fixture
def feeder():
    t = [100.0]
    f = DemoFeeder("normal", Readings(lambda: t[0]), clock=lambda: t[0])
    f.prepare(90.0)
    return f


def test_the_page_has_a_strict_policy_and_no_inline_code():
    _, client = _console()
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-security-policy"] == CSP
    assert page.headers["x-frame-options"] == "DENY"
    html = (STATIC / "index.html").read_text()
    assert re.search(r"<script(?![^>]*\bsrc=)", html) is None and "<style" not in html
    assert re.search(r"\son[a-z]+\s*=", html) is None and "style=" not in html
    for text in (html, (STATIC / "console.js").read_text(), (STATIC / "console.css").read_text()):
        urls = re.findall(r"(?:https?|wss?)://[^\s\"'`]+", text)
        assert all(url.startswith("http://127.0.0.1:") for url in urls)  # loopback only
    assert "innerHTML" not in (STATIC / "console.js").read_text()
    assert client.get("/static/console.js").status_code == 200
    assert client.get("/static/../server.py").status_code == 404


def test_a_rebound_host_name_or_a_remote_peer_is_refused():
    _, client = _console()
    assert client.get("/api/state", headers={"host": "evil.example:8445"}).status_code == 403
    _, remote = _console(clients=frozenset({"127.0.0.1", "::1"}))  # TestClient is not loopback
    assert remote.get("/").status_code == 403


@pytest.mark.parametrize("headers", [
    {},  # no Origin
    {"origin": "http://evil.example"},
    {"origin": "http://127.0.0.1:9999"},
    {**ORIGIN, "sec-fetch-site": "cross-site"},
], ids=["no-origin", "other-site", "other-port", "cross-site-fetch"])
def test_buttons_refuse_requests_from_other_origins(feeder, headers):
    _, client = _console(feeder=feeder)
    response = client.post("/api/story", json={"story": "cardiac"}, headers=headers)
    assert response.status_code == 403
    assert feeder.story == "normal"  # nothing happened


def test_buttons_refuse_a_form_post_even_from_the_same_origin(feeder):
    _, client = _console(feeder=feeder)
    response = client.post("/api/story", content="story=cardiac", headers={
        **ORIGIN, "content-type": "application/x-www-form-urlencoded"})
    assert response.status_code == 403 and feeder.story == "normal"


def test_cardiac_now_starts_the_event_at_the_press(feeder):
    _, client = _console(feeder=feeder)
    response = client.post("/api/story", json={"story": "cardiac"}, headers=ORIGIN)
    assert response.status_code == 200
    assert response.json()["story"] == "cardiac" and feeder.story == "cardiac"
    assert feeder.event_at_s == pytest.approx(10.0 + 1.0)  # 10 s in, plus the trigger lead
    back = client.post("/api/story", json={"story": "normal"}, headers=ORIGIN)
    assert back.json()["event_at_s"] is None and feeder.story == "normal"


@pytest.mark.parametrize("body", [{"story": "heart"}, {"story": "cardiac", "x": 1}, {}])
def test_a_bad_story_is_refused(feeder, body):
    _, client = _console(feeder=feeder)
    assert client.post("/api/story", json=body, headers=ORIGIN).status_code == 422


def test_a_story_before_the_demo_started_is_a_conflict():
    unstarted = DemoFeeder("normal", Readings(), clock=lambda: 0.0)
    _, client = _console(feeder=unstarted)
    assert client.post("/api/story", json={"story": "cardiac"}, headers=ORIGIN).status_code == 409


def test_drive_sets_speed_then_the_throttle_that_holds_it():
    car = FakeCar()
    _, client = _console(car=car)
    response = client.post("/api/car/drive", json={"kmh": 72}, headers=ORIGIN)
    assert response.status_code == 200 and response.json()["speed_kmh"] == 72
    assert car.calls == [("POST", "/speed", {"kmh": 72.0}),
                         ("POST", "/pedals", {"accel_pct": 13, "brake_pct": 0})]
    assert hold_throttle_pct(90) == 17
    assert client.post("/api/car/drive", json={"kmh": 400}, headers=ORIGIN).status_code == 422
    assert client.post("/api/car/drive", json={"kmh": 90}).status_code == 403  # no Origin


def test_car_errors_are_reported_not_raised():
    _, client = _console(car=FakeCar())
    cancel = client.post("/api/car/cancel", json={}, headers=ORIGIN)
    assert cancel.status_code == 409 and "wired" in cancel.json()["error"]
    _, offline = _console(car=FakeCar(up=False))
    response = offline.post("/api/car/drive", json={"kmh": 90}, headers=ORIGIN)
    assert response.status_code == 502 and "salus.vehicle" in response.json()["error"]


def test_without_webcam_or_phone_the_page_says_so():
    _, client = _console()
    state = client.get("/api/state").json()
    assert state["webcam"] == {"enabled": False, "summary": None}
    assert state["phone"] == {"enabled": False, "paired": False}
    assert client.get("/api/camera.mjpg").status_code == 404
    assert client.get("/api/pairing.svg").status_code == 404


def test_the_pairing_qr_is_served_when_there_is_a_phone():
    _, client = _console(pairing_url="https://192.0.2.1:8444/#" + "t" * 22)
    response = client.get("/api/pairing.svg")
    assert response.status_code == 200 and response.headers["content-type"] == "image/svg+xml"
    assert b"<svg" in response.content


async def test_the_timeline_records_every_state_with_its_time():
    hub = ConsoleHub(clock=iter([0.0, 3.0, 5.5]).__next__)
    await hub.publish(HmiEvent(SystemState.ALERT, challenge_id=2))
    await hub.publish(HmiEvent(SystemState.STOPPED, first_aid=EventClass.C1_CARDIAC))
    assert hub.timeline[0] == {"t": 3.0, "state": "ALERT", "detail": "prompt #2"}
    assert hub.timeline[1]["detail"] == "first aid C1_CARDIAC"
    assert hub.timeline[1]["t"] == 5.5


def test_events_stream_sends_the_snapshot(feeder):
    hub, client = _console(feeder=feeder)
    hub.closing = True  # one event, then the stream ends
    with client.stream("GET", "/api/events") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        text = response.read().decode()
    event = json.loads(text.removeprefix("data: ").strip())
    assert event["demo"]["story"] == "normal" and event["car"]["speed_kmh"] == 0.0
    assert "readings_line" in event and "families" in event


def test_the_camera_stream_sends_the_analysed_frame_as_jpeg():
    preview = CameraPreview(clock=lambda: 0.0)
    frame = np.full((480, 640, 3), 120, np.uint8)
    obs = FaceObservation(face=True, brightness=120.0, eyes_closed=True, face_cy=0.9)
    preview.offer(frame, obs, Evidence(Family.RESPONSIVENESS, "webcam", 0.0, 0.8, 0.9,
                                       Hint.COLLAPSE), (200, 100, 200, 200))
    hub, client = _console(preview=preview, webcam=True)
    hub.closing = True
    with client.stream("GET", "/api/camera.mjpg") as response:
        assert "multipart/x-mixed-replace" in response.headers["content-type"]
        body = response.read()
    assert body.startswith(b"--frame\r\nContent-Type: image/jpeg") and b"\xff\xd8" in body
    summary = client.get("/api/state").json()["webcam"]["summary"]
    assert summary["eyes"] == "closed" and summary["head_drop"] is True


def test_the_console_exists_only_in_demo_mode():
    demo = build_system(build_parser().parse_args(["--demo", "normal", "--no-phone",
                                                    "--no-webcam"]))
    try:
        assert demo.console_app is not None and demo.console.dms is demo.dms
        assert demo.console.webcam is False and demo.console in demo.hmi._sinks
    finally:
        demo.close()
    off = build_system(build_parser().parse_args(["--demo", "normal", "--no-phone",
                                                   "--no-webcam", "--console-port", "0"]))
    plain = build_system(build_parser().parse_args(["--scenario", "cardiac", "--no-phone",
                                                     "--no-webcam"]))
    try:
        assert off.console_app is None and plain.console_app is None
    finally:
        off.close()
        plain.close()


def test_a_console_port_clash_is_refused():
    args = build_parser().parse_args(["--demo", "normal", "--no-phone", "--no-webcam",
                                      "--console-port", "8444"])
    with pytest.raises(SystemExit):
        build_system(args)
