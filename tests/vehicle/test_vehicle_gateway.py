"""The gateway between the DMS segment and the chassis segment, on the virtual bus."""

import base64
import json
from pathlib import Path

import can
import httpx
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from vehicle_fakes import FakeClock, FakeDms

from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import PSAP_PATH, SEALED_LEN, CanId, SystemState
from cabinguard.protocol.secure_frame import FRAME_LEN
from cabinguard.vehicle import gateway as gateway_module
from cabinguard.vehicle.gateway import Gateway, PsapForwarder, psap_endpoint


def drain(bus: can.BusABC) -> list[can.Message]:
    out = []
    while (msg := bus.recv(0)) is not None:
        out.append(msg)
    return out


class Net:
    """A node on each segment with the gateway between them."""

    def __init__(self, *, suppress_echo: bool = False) -> None:
        self.clock = FakeClock()
        self.dms = open_bus(Segment.DMS)
        self.chassis = open_bus(Segment.CHASSIS)
        self._gw_dms = open_bus(Segment.DMS)
        self._gw_chassis = open_bus(Segment.CHASSIS)
        self.reports: list[bytes] = []
        self.gateway = Gateway(self._gw_dms, self._gw_chassis, report_sink=self.reports.append,
                               clock=self.clock, suppress_echo=suppress_echo)

    def from_dms(self, can_id: int, data: bytes) -> list[can.Message]:
        """Send on the DMS segment and return what came out on the chassis."""
        self.dms.send(to_message(can_id, data))
        self.gateway.pump()
        return drain(self.chassis)

    def from_chassis(self, can_id: int, data: bytes) -> list[can.Message]:
        self.chassis.send(to_message(can_id, data))
        self.gateway.pump()
        return drain(self.dms)

    def close(self) -> None:
        for bus in (self.dms, self.chassis, self._gw_dms, self._gw_chassis):
            bus.shutdown()


@pytest.fixture
def net():
    net = Net()
    yield net
    net.close()


FRAME = bytes(range(FRAME_LEN))
BLOB = bytes(range(SEALED_LEN))


# --- what passes -------------------------------------------------------------------------------


@pytest.mark.parametrize("can_id", [CanId.DMS_STATUS, CanId.MRM_REQUEST])
def test_status_and_request_pass_to_the_chassis_unchanged(net, can_id):
    (out,) = net.from_dms(can_id, FRAME)
    assert (out.arbitration_id, bytes(out.data), out.is_extended_id) == (can_id, FRAME, False)
    assert net.gateway.snapshot()["dms_to_chassis.forwarded"] == 1


@pytest.mark.parametrize("can_id", [CanId.MRM_ACK, CanId.VEH_STATE])
def test_ack_and_vehicle_state_pass_to_the_dms_unchanged(net, can_id):
    (out,) = net.from_chassis(can_id, FRAME)
    assert (out.arbitration_id, bytes(out.data)) == (can_id, FRAME)
    assert net.gateway.snapshot()["chassis_to_dms.forwarded"] == 1


def test_real_sealed_frames_pass_untouched(net):
    dms = FakeDms()
    frame = dms.status(SystemState.MONITORING)
    (out,) = net.from_dms(CanId.DMS_STATUS, frame)
    assert bytes(out.data) == frame


# --- what is dropped ---------------------------------------------------------------------------


@pytest.mark.parametrize("can_id", [
    0x000, 0x123, 0x7DF, 0x7FF,
    CanId.ADAS_NONCE,  # classic-profile ID, not used on this link
    CanId.MRM_ACK,  # an ECU answer forged on the DMS segment
    CanId.VEH_STATE,
])
def test_unlisted_ids_from_the_dms_side_are_dropped_and_counted(net, can_id):
    assert net.from_dms(can_id, FRAME) == []
    counters = net.gateway.snapshot()
    assert counters["dms_to_chassis.dropped.unlisted_id"] == 1
    assert "dms_to_chassis.forwarded" not in counters


@pytest.mark.parametrize("can_id", [
    0x123, 0x244, CanId.DMS_STATUS, CanId.MRM_REQUEST, CanId.EMERGENCY_INFO,
])
def test_unlisted_ids_from_the_chassis_side_are_dropped_and_counted(net, can_id):
    assert net.from_chassis(can_id, FRAME) == []
    assert net.gateway.snapshot()["chassis_to_dms.dropped.unlisted_id"] == 1
    assert net.reports == []


@pytest.mark.parametrize("length", [0, 1, 7, 8, 12, 16, 24, 32, 48, 64])
@pytest.mark.parametrize("can_id", [CanId.DMS_STATUS, CanId.MRM_REQUEST])
def test_listed_ids_with_the_wrong_length_are_dropped(net, can_id, length):
    assert net.from_dms(can_id, bytes(length)) == []
    assert net.gateway.snapshot()["dms_to_chassis.dropped.length"] == 1


@pytest.mark.parametrize("can_id", [CanId.MRM_ACK, CanId.VEH_STATE])
def test_wrong_length_towards_the_dms_is_dropped(net, can_id):
    assert net.from_chassis(can_id, bytes(8)) == []
    assert net.gateway.snapshot()["chassis_to_dms.dropped.length"] == 1


def lookalike(can_id: int, kind: str, data: bytes = FRAME) -> can.Message:
    if kind == "extended":
        return can.Message(arbitration_id=can_id, data=data, is_extended_id=True, is_fd=True)
    if kind == "remote":
        return can.Message(arbitration_id=can_id, is_extended_id=False, is_remote_frame=True,
                           dlc=8)
    return can.Message(arbitration_id=can_id, data=data[:8], is_extended_id=False,
                       is_error_frame=True)


@pytest.mark.parametrize("kind", ["extended", "remote", "error"])
@pytest.mark.parametrize("can_id", [CanId.DMS_STATUS, CanId.MRM_REQUEST])
def test_lookalikes_of_protected_ids_are_dropped_before_the_allow_list(net, can_id, kind):
    net.dms.send(lookalike(can_id, kind))
    net.gateway.pump()
    assert drain(net.chassis) == []
    assert net.gateway.snapshot() == {"dms_to_chassis.dropped.frame_type": 1}


@pytest.mark.parametrize("kind", ["extended", "remote", "error"])
@pytest.mark.parametrize("can_id", [CanId.MRM_ACK, CanId.VEH_STATE])
def test_lookalikes_towards_the_dms_are_dropped(net, can_id, kind):
    net.chassis.send(lookalike(can_id, kind))
    net.gateway.pump()
    assert drain(net.dms) == []
    assert net.gateway.snapshot() == {"chassis_to_dms.dropped.frame_type": 1}


@pytest.mark.parametrize("kind", ["extended", "remote", "error"])
def test_lookalike_of_the_emergency_report_is_neither_posted_nor_forwarded(net, kind):
    net.dms.send(lookalike(CanId.EMERGENCY_INFO, kind, BLOB))
    net.gateway.pump()
    assert net.reports == []
    assert drain(net.chassis) == []
    assert net.gateway.snapshot() == {"dms_to_chassis.dropped.frame_type": 1}


def test_lookalike_is_counted_even_when_it_copies_a_frame_the_gateway_just_sent():
    net = Net(suppress_echo=True)
    try:
        (out,) = net.from_dms(CanId.DMS_STATUS, FRAME)
        net.gateway.from_chassis(lookalike(out.arbitration_id, "extended", bytes(out.data)))
        assert net.gateway.snapshot()["chassis_to_dms.dropped.frame_type"] == 1
    finally:
        net.close()


# --- rate limits -------------------------------------------------------------------------------


@pytest.mark.parametrize(("can_id", "limit"), [(CanId.DMS_STATUS, 15), (CanId.MRM_REQUEST, 12)])
def test_flood_is_cut_to_the_rate_limit(net, can_id, limit):
    passed = 0
    for _ in range(100):  # 100 frames in 0.5 s
        passed += len(net.from_dms(can_id, FRAME))
        net.clock.advance(0.005)
    assert passed == limit
    assert net.gateway.snapshot()["dms_to_chassis.dropped.rate"] == 100 - limit
    net.clock.advance(1.0)
    assert len(net.from_dms(can_id, FRAME)) == 1


def test_honest_10_hz_heartbeat_is_never_rate_limited(net):
    passed = 0
    for _ in range(100):
        passed += len(net.from_dms(CanId.DMS_STATUS, FRAME))
        net.clock.advance(0.1)
    assert passed == 100


def test_rate_limits_are_per_id(net):
    for _ in range(20):
        net.from_dms(CanId.DMS_STATUS, FRAME)
    assert len(net.from_dms(CanId.MRM_REQUEST, FRAME)) == 1


# --- the emergency report ----------------------------------------------------------------------


def test_emergency_report_goes_to_the_emergency_centre_and_never_to_the_chassis(net):
    assert net.from_dms(CanId.EMERGENCY_INFO, BLOB) == []
    assert net.reports == [BLOB]
    assert net.gateway.snapshot()["emergency.accepted"] == 1


@pytest.mark.parametrize("length", [8, 20, 32, 64])
def test_emergency_report_of_the_wrong_length_is_dropped(net, length):
    assert net.from_dms(CanId.EMERGENCY_INFO, bytes(length)) == []
    assert net.reports == []
    assert net.gateway.snapshot()["emergency.dropped.length"] == 1


def test_emergency_reports_are_rate_limited(net):
    for i in range(50):
        net.from_dms(CanId.EMERGENCY_INFO, bytes([i]) * SEALED_LEN)
    assert 1 <= len(net.reports) <= 5
    assert net.gateway.snapshot()["emergency.dropped.rate"] == 50 - len(net.reports)


FD_LENGTHS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64]


@settings(max_examples=300, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    can_id=st.one_of(st.sampled_from([int(i) for i in CanId]), st.integers(0, 0x7FF)),
    length=st.sampled_from(FD_LENGTHS),
    fill=st.integers(0, 255),
)
def test_only_allow_listed_frames_ever_reach_the_chassis(net, can_id, length, fill):
    net.clock.advance(1.0)  # keep the rate limiter out of this property
    out = net.from_dms(can_id, bytes([fill]) * length)
    for msg in out:
        assert msg.arbitration_id in (CanId.DMS_STATUS, CanId.MRM_REQUEST)
        assert msg.arbitration_id != CanId.EMERGENCY_INFO
        assert len(msg.data) == FRAME_LEN
    expected = can_id in (CanId.DMS_STATUS, CanId.MRM_REQUEST) and length == FRAME_LEN
    assert len(out) == int(expected)


# --- counters, echoes, keys --------------------------------------------------------------------


def test_counters_are_a_plain_snapshot_for_the_benchmark(net):
    net.from_dms(CanId.DMS_STATUS, FRAME)
    net.from_dms(0x123, FRAME)
    snapshot = net.gateway.snapshot()
    assert snapshot == {"dms_to_chassis.forwarded": 1, "dms_to_chassis.dropped.unlisted_id": 1}
    snapshot["dms_to_chassis.forwarded"] = 99
    assert net.gateway.snapshot()["dms_to_chassis.forwarded"] == 1


def test_own_frames_heard_back_on_a_broadcast_backend_are_not_counted_as_attacks():
    net = Net(suppress_echo=True)
    try:
        (out,) = net.from_dms(CanId.DMS_STATUS, FRAME)
        # The UDP backend delivers the gateway's own transmission back to it.
        net.gateway.from_chassis(out)
        assert "chassis_to_dms.dropped.unlisted_id" not in net.gateway.snapshot()
        # The same bytes a second time are not an echo: somebody else sent them.
        net.gateway.from_chassis(out)
        assert net.gateway.snapshot()["chassis_to_dms.dropped.unlisted_id"] == 1
        assert drain(net.dms) == []
    finally:
        net.close()


def test_gateway_holds_no_keys():
    names = set(vars(gateway_module))
    assert not names & {"Sender", "Receiver", "load_or_create_key", "open_sealed", "seal",
                        "derive_permit", "check_permit", "keys", "AESGCM"}
    source = Path(gateway_module.__file__).read_text()
    assert "protocol.keys" not in source
    assert "secure_frame" not in source


# --- posting to the emergency centre -----------------------------------------------------------


def recording_client(statuses: list[int], seen: list[httpx.Request]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(statuses.pop(0) if statuses else 200)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_forwarder_posts_the_blob_as_base64_json():
    seen: list[httpx.Request] = []
    forwarder = PsapForwarder("http://127.0.0.1:8443", client=recording_client([], seen))
    forwarder.submit(BLOB)
    await forwarder.flush()
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == "http://127.0.0.1:8443" + PSAP_PATH
    assert json.loads(request.content) == {"blob_b64": base64.b64encode(BLOB).decode()}
    assert forwarder.counters["emergency.posted"] == 1


async def test_forwarder_retries_when_the_emergency_centre_is_briefly_down():
    seen: list[httpx.Request] = []
    forwarder = PsapForwarder("http://127.0.0.1:8443", client=recording_client([503, 503], seen),
                              retry_s=0.0)
    forwarder.submit(BLOB)
    await forwarder.flush()
    assert len(seen) == 3
    assert forwarder.counters["emergency.posted"] == 1


async def test_forwarder_gives_up_after_its_attempts_and_counts_the_failure():
    seen: list[httpx.Request] = []
    forwarder = PsapForwarder("http://127.0.0.1:8443",
                              client=recording_client([500] * 10, seen), retry_s=0.0)
    forwarder.submit(BLOB)
    await forwarder.flush()
    assert len(seen) == 3
    assert forwarder.counters["emergency.post_failed"] == 1
    forwarder.submit(BLOB)  # the DMS sends the report again: worth another try
    await forwarder.flush()
    assert len(seen) == 6


async def test_forwarder_does_not_retry_a_report_the_centre_refused():
    seen: list[httpx.Request] = []
    forwarder = PsapForwarder("http://127.0.0.1:8443", client=recording_client([400], seen),
                              retry_s=0.0)
    forwarder.submit(BLOB)
    await forwarder.flush()
    assert len(seen) == 1
    assert forwarder.counters["emergency.refused"] == 1


async def test_forwarder_posts_a_repeated_report_only_once():
    seen: list[httpx.Request] = []
    forwarder = PsapForwarder("http://127.0.0.1:8443", client=recording_client([], seen))
    for _ in range(5):
        forwarder.submit(BLOB)
    await forwarder.flush()
    forwarder.submit(BLOB)
    await forwarder.flush()
    assert len(seen) == 1
    assert forwarder.counters["emergency.dropped.duplicate"] == 5


async def test_forwarder_survives_a_connection_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    forwarder = PsapForwarder("http://127.0.0.1:8443", retry_s=0.0,
                              client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    forwarder.submit(BLOB)
    await forwarder.flush()
    assert forwarder.counters["emergency.post_failed"] == 1


def test_emergency_centre_address_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("CABINGUARD_PSAP_URL", raising=False)
    assert psap_endpoint() == "http://127.0.0.1:8443" + PSAP_PATH
    monkeypatch.setenv("CABINGUARD_PSAP_URL", "https://psap.example:9443/")
    assert psap_endpoint() == "https://psap.example:9443" + PSAP_PATH


@pytest.mark.parametrize("url", [
    "ftp://127.0.0.1", "file:///etc/passwd", "127.0.0.1:8443", "http://",
    "http://user:secret@127.0.0.1:8443", "http://127.0.0.1:8443/other?x=1",
])
def test_emergency_centre_address_must_be_a_plain_http_origin(monkeypatch, url):
    monkeypatch.setenv("CABINGUARD_PSAP_URL", url)
    with pytest.raises(ValueError):
        psap_endpoint()


def test_emergency_report_id_is_on_neither_forwarding_list():
    assert CanId.EMERGENCY_INFO not in gateway_module.DMS_TO_CHASSIS
    assert CanId.EMERGENCY_INFO not in gateway_module.CHASSIS_TO_DMS
    assert set(gateway_module.DMS_TO_CHASSIS) == {CanId.DMS_STATUS, CanId.MRM_REQUEST}
    assert set(gateway_module.CHASSIS_TO_DMS) == {CanId.MRM_ACK, CanId.VEH_STATE}
