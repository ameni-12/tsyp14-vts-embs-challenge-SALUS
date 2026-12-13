"""Phone link: pairing, one phone at a time, message validation, and the three sinks."""

import asyncio
import json
import time
import warnings

import pytest
from starlette.websockets import WebSocketDisconnect

with warnings.catch_warnings():
    # Starlette 1.10 deprecates httpx in its TestClient in favour of httpx2, which is not
    # installed here. Silence that one warning at import; TestClient still works with httpx.
    warnings.filterwarnings("ignore", message=r"Using `httpx` with `starlette.testclient`")
    from starlette.testclient import TestClient

from salus.hmi.server import PhoneHmi, create_app
from salus.protocol.ids import EventClass, Family, SystemState
from salus.protocol.interfaces import Hint, HmiEvent

TOKEN = "Zq3v-8kP_r2mXc4nT0yW1a"  # 22 url-safe characters = 128 bits
ORIGIN = "https://192.168.1.20:8443"
GOOD = {"origin": ORIGIN}


class RecordingSamples:
    def __init__(self):
        self.batches = []

    def put_samples(self, batch):
        self.batches.append(batch)


class RecordingEvidence:
    def __init__(self):
        self.items = []

    def put(self, evidence):
        self.items.append(evidence)


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def rig():
    samples, evidence = RecordingSamples(), RecordingEvidence()
    app = create_app(
        evidence,
        samples,
        TOKEN,
        lambda: 100.0,
        allowed_origins={ORIGIN},
        auth_timeout_s=0.3,
    )
    with TestClient(app, base_url="https://192.168.1.20:8443") as client:
        yield app, client, samples, evidence


def pair(ws):
    ws.send_json({"type": "hello", "token": TOKEN})
    reply = next_non_heartbeat(ws)
    assert reply["type"] == "paired"
    return reply


def next_non_heartbeat(ws):
    while True:
        message = ws.receive_json()
        if message["type"] != "hb":
            return message


def expect_closed(ws, code):
    with pytest.raises(WebSocketDisconnect) as closed:
        while True:
            ws.receive_json()
    assert closed.value.code == code


# --- pairing -------------------------------------------------------------------------------


def test_right_token_pairs(rig):
    _, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)


def test_wrong_token_is_refused(rig):
    app, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        ws.send_json({"type": "hello", "token": "A" * 22})
        expect_closed(ws, 1008)
    assert app.state.stats.refused["bad_token"] == 1


def test_late_token_is_refused(rig):
    app, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        time.sleep(0.5)
        ws.send_json({"type": "hello", "token": TOKEN})
        expect_closed(ws, 1008)
    assert app.state.stats.refused["auth_timeout"] == 1


def test_first_message_must_be_hello(rig):
    _, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        ws.send_json({"type": "ppg", "fs": 30, "red": [1.0]})
        expect_closed(ws, 1008)


def test_foreign_origin_is_refused(rig):
    app, client, _, _ = rig
    evil = {"origin": "https://evil.example"}
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws", headers=evil) as ws:
        ws.receive_json()
    assert app.state.stats.refused["origin"] == 1


def test_missing_origin_is_refused(rig):
    _, client, _, _ = rig
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws") as ws:
        ws.receive_json()


def test_second_phone_is_refused_while_first_is_connected(rig):
    app, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as first:
        pair(first)
        with client.websocket_connect("/ws", headers=GOOD) as second:
            second.send_json({"type": "hello", "token": TOKEN})
            expect_closed(second, 4409)
        first.send_json({"type": "ping"})
        assert next_non_heartbeat_or_none(first) is None
    assert app.state.stats.refused["busy"] == 1


def next_non_heartbeat_or_none(ws):
    """The first phone keeps working: it only gets heartbeats."""
    message = ws.receive_json()
    return None if message["type"] == "hb" else message


def test_phone_can_reconnect_after_disconnect(rig):
    _, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)


# --- samples and responses -----------------------------------------------------------------


def test_valid_ppg_batch_reaches_sample_sink(rig):
    _, client, samples, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_json({"type": "ppg", "fs": 30, "red": [120.5, 121.0, 119.75]})
        assert wait_until(lambda: samples.batches)
    batch = samples.batches[0]
    assert batch.kind == "ppg"
    assert batch.fs == 30.0
    assert batch.channels == {"red": (120.5, 121.0, 119.75)}
    # Server clock: the last sample arrived "now" (100.0), so the first was 2/30 s earlier.
    assert batch.t == pytest.approx(100.0 - 2 / 30)


def test_valid_imu_batch_with_gyro_reaches_sample_sink(rig):
    _, client, samples, _ = rig
    message = {"type": "imu", "fs": 60, "ax": [0.1, 0.2], "ay": [9.8, 9.7], "az": [0.0, 0.1],
               "gx": [0.01, 0.02], "gy": [0.0, 0.0], "gz": [0.0, -0.01]}
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_json(message)
        assert wait_until(lambda: samples.batches)
    batch = samples.batches[0]
    assert batch.kind == "imu"
    assert set(batch.channels) == {"ax", "ay", "az", "gx", "gy", "gz"}


def test_phone_timestamp_field_is_rejected(rig):
    app, client, samples, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_json({"type": "ppg", "fs": 30, "red": [1.0], "t": 5.0})
        ws.send_json({"type": "ping"})
        assert wait_until(lambda: app.state.stats.rejected["schema"] == 1)
    assert samples.batches == []


def test_response_to_current_challenge_reaches_evidence_sink(rig):
    app, client, _, evidence = rig
    hmi: PhoneHmi = app.state.hmi
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        asyncio.run(hmi.publish(HmiEvent(SystemState.ALERT, challenge_id=7)))
        assert next_non_heartbeat(ws)["challenge_id"] == 7
        ws.send_json({"type": "response", "challenge_id": 7})
        assert wait_until(lambda: evidence.items)
    item = evidence.items[0]
    assert item.family is Family.RESPONSIVENESS
    assert item.source == "phone-button"
    assert item.t == 100.0
    assert (item.score, item.sqi, item.hint) == (0.0, 1.0, Hint.RESPONDED)


def test_response_to_old_challenge_is_rejected(rig):
    app, client, _, evidence = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        asyncio.run(app.state.hmi.publish(HmiEvent(SystemState.ALERT, challenge_id=8)))
        next_non_heartbeat(ws)
        ws.send_json({"type": "response", "challenge_id": 7})
        assert wait_until(lambda: app.state.stats.rejected["stale_challenge"] == 1)
    assert evidence.items == []


def test_response_after_alert_phase_is_rejected(rig):
    """Once the car is stopping, "I'm OK" on the phone must not count: the cancel is wired."""
    app, client, _, evidence = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        asyncio.run(app.state.hmi.publish(HmiEvent(SystemState.VERIFICATION, challenge_id=9)))
        next_non_heartbeat(ws)
        asyncio.run(app.state.hmi.publish(HmiEvent(SystemState.DECELERATING, challenge_id=9)))
        next_non_heartbeat(ws)
        ws.send_json({"type": "response", "challenge_id": 9})
        assert wait_until(lambda: app.state.stats.rejected["stale_challenge"] == 1)
    assert evidence.items == []


def test_second_response_to_same_challenge_is_rejected(rig):
    app, client, _, evidence = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        asyncio.run(app.state.hmi.publish(HmiEvent(SystemState.ALERT, challenge_id=3)))
        next_non_heartbeat(ws)
        ws.send_json({"type": "response", "challenge_id": 3})
        ws.send_json({"type": "response", "challenge_id": 3})
        assert wait_until(lambda: app.state.stats.rejected["stale_challenge"] == 1)
    assert len(evidence.items) == 1


def test_silent_phone_is_dropped_and_slot_freed():
    samples, evidence = RecordingSamples(), RecordingEvidence()
    app = create_app(evidence, samples, TOKEN, lambda: 0.0, allowed_origins={ORIGIN},
                     idle_timeout_s=0.3)
    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=GOOD) as ws:
            pair(ws)
            expect_closed(ws, 1001)
        assert not app.state.hmi.connected
        with client.websocket_connect("/ws", headers=GOOD) as ws:
            pair(ws)
            assert app.state.hmi.connected


def test_default_origin_policy_is_same_origin_on_an_ip_address():
    samples, evidence = RecordingSamples(), RecordingEvidence()
    app = create_app(evidence, samples, TOKEN, lambda: 0.0)
    url = "wss://192.168.1.20:8443/ws"  # TestClient ignores base_url for WebSockets
    with TestClient(app) as client:
        with client.websocket_connect(url, headers=GOOD) as ws:
            pair(ws)
        other = {"origin": "https://10.0.0.9:8443"}
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(url, headers=other) as ws:
            ws.receive_json()


def test_default_origin_policy_refuses_dns_names():
    """A DNS name could be rebound to the laptop by a hostile page: only IP literals pass."""
    samples, evidence = RecordingSamples(), RecordingEvidence()
    app = create_app(evidence, samples, TOKEN, lambda: 0.0)
    url, evil = "wss://evil.example:8443/ws", {"origin": "https://evil.example:8443"}
    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(url, headers=evil) as ws,
    ):
        ws.receive_json()
    assert app.state.stats.refused["origin"] == 1


# --- rejected messages: counted, connection kept -------------------------------------------


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("not json", "schema"),
        ('{"type": "ppg", "fs": 30}', "schema"),
        ('{"type": "ppg", "fs": -1, "red": [1.0]}', "schema"),
        ('{"type": "ppg", "fs": 30, "red": []}', "schema"),
        ('{"type": "ppg", "fs": 30, "red": ["1"]}', "schema"),
        ('{"type": "ppg", "fs": 30, "red": [true]}', "schema"),
        ('{"type": "ppg", "fs": 30, "red": [NaN]}', "schema"),
        ('{"type": "imu", "fs": 60, "ax": [1.0], "ay": [1.0, 2.0], "az": [1.0]}', "schema"),
        ('{"type": "imu", "fs": 60, "ax": [1], "ay": [1], "az": [1], "gx": [1]}', "schema"),
        ('{"type": "launch", "x": 1}', "schema"),
        ('{"type": "response", "challenge_id": -1}', "schema"),
        ('["ppg"]', "schema"),
        ('{"type": "ppg", "fs": 0.5, "red": [1.0]}', "schema"),
        ('{"type": "ppg", "fs": 30, "red": [1e999]}', "schema"),
        (json.dumps({"type": "ppg", "fs": 10, "red": [1.0] * 100}), "schema"),  # 10 s span
        ('{"type": "hello", "token": "x"}', "schema"),  # already paired
    ],
)
def test_malformed_message_is_rejected_and_counted(rig, raw, reason):
    app, client, samples, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_text(raw)
        assert wait_until(lambda: app.state.stats.rejected[reason] == 1)
        ws.send_json({"type": "ppg", "fs": 30, "red": [1.0]})
        assert wait_until(lambda: samples.batches), "connection must survive a rejected message"


def test_oversized_message_is_rejected_and_counted(rig):
    app, client, samples, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_text(json.dumps({"type": "ppg", "fs": 30, "red": [1.0] * 40000}))
        assert wait_until(lambda: app.state.stats.rejected["oversize"] == 1)
        ws.send_json({"type": "ppg", "fs": 30, "red": [1.0]})
        assert wait_until(lambda: samples.batches)


def test_too_many_samples_is_rejected(rig):
    app, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_json({"type": "ppg", "fs": 30, "red": [1.0] * 513})
        assert wait_until(lambda: app.state.stats.rejected["schema"] == 1)


def test_binary_message_is_rejected_and_counted(rig):
    app, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_bytes(b"\x00\x01")
        assert wait_until(lambda: app.state.stats.rejected["binary"] == 1)


def test_message_flood_is_rate_limited():
    samples, evidence = RecordingSamples(), RecordingEvidence()
    app = create_app(evidence, samples, TOKEN, lambda: 0.0, allowed_origins={ORIGIN},
                     rate_per_s=1.0, burst=3)
    with TestClient(app) as client2, client2.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        for _ in range(6):
            ws.send_json({"type": "ppg", "fs": 30, "red": [1.0]})
        assert wait_until(lambda: app.state.stats.rejected["rate"] >= 3)
    assert len(samples.batches) <= 3


def test_failing_sink_does_not_drop_the_phone(rig):
    class Broken:
        def put_samples(self, batch):
            raise RuntimeError("downstream bug")

    evidence = RecordingEvidence()
    app = create_app(evidence, Broken(), TOKEN, lambda: 0.0, allowed_origins={ORIGIN})
    with TestClient(app) as client2, client2.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        ws.send_json({"type": "ppg", "fs": 30, "red": [1.0]})
        assert wait_until(lambda: app.state.stats.rejected["sink_error"] == 1)
        ws.send_json({"type": "ping"})
        ws.receive_json()


# --- events to the phone -------------------------------------------------------------------


def test_hmi_event_reaches_the_phone(rig):
    app, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        event = HmiEvent(SystemState.STOPPED, first_aid=EventClass.C1_CARDIAC)
        asyncio.run(app.state.hmi.publish(event))
        message = next_non_heartbeat(ws)
    pad = message.pop("pad")
    assert message == {
        "type": "state",
        "state": "STOPPED",
        "challenge_id": None,
        "first_aid": "C1_CARDIAC",
        "lost_sensor": None,
        "code": None,
        "answer": True,
    }
    assert pad.strip() == ""


def test_last_state_is_replayed_on_pairing(rig):
    app, client, _, _ = rig
    asyncio.run(app.state.hmi.publish(HmiEvent(SystemState.DEGRADED, lost_sensor="webcam")))
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        message = next_non_heartbeat(ws)
    assert message["state"] == "DEGRADED"
    assert message["lost_sensor"] == "webcam"


def test_publish_without_phone_does_not_fail():
    asyncio.run(PhoneHmi().publish(HmiEvent(SystemState.MONITORING)))


def test_server_sends_heartbeats(rig):
    _, client, _, _ = rig
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        pair(ws)
        assert ws.receive_json()["type"] == "hb"


# --- the page and its headers --------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/static/style.css"])
def test_page_has_security_headers(rig, path):
    _, client, _, _ = rig
    response = client.get(path)
    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp
    assert "http" not in csp  # no external origins
    assert "frame-ancestors 'none'" in csp
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "set-cookie" not in response.headers


def test_page_has_no_inline_script_and_no_external_url(rig):
    _, client, _, _ = rig
    html = client.get("/").text
    assert "<script>" not in html
    assert "https://" not in html and "http://" not in html


def test_unknown_static_path_is_404(rig):
    _, client, _, _ = rig
    assert client.get("/static/../server.py").status_code == 404
    assert client.get("/static/nope.js").status_code == 404


def test_api_docs_are_disabled(rig):
    _, client, _, _ = rig
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
