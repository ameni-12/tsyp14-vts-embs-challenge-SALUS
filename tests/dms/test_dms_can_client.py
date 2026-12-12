"""The DMS bus client: sealed heartbeat, authenticated reception, permit and sealed report."""

import can
import pytest

from cabinguard.dms.can_client import EMERGENCY_REPEATS, CanClient
from cabinguard.protocol import keys
from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import (
    DECEL_CAP_DMS2,
    NONCE_LIFETIME_S,
    SEALED_LEN,
    AckStatus,
    CanId,
    EventClass,
    Family,
    MrmStatus,
    ReasonCode,
    RequestType,
    SystemState,
)
from cabinguard.protocol.messages import DmsStatus, MrmAck, MrmRequest, VehState
from cabinguard.protocol.permit import check_permit
from cabinguard.protocol.sealed import EmergencyInfo, SealError, open_sealed
from cabinguard.protocol.secure_frame import FRAME_LEN, Receiver, Sender

S = SystemState
INFO = EmergencyInfo(EventClass.C1_CARDIAC, 87, frozenset({Family.CARDIAC, Family.MOTION}),
                     1_797_000_000, 36.80650, 10.18150, 0, 4242)


def status(state: SystemState = S.MONITORING) -> DmsStatus:
    return DmsStatus(state, 12, frozenset({Family.CARDIAC, Family.MOTION}), 0)


class Peer:
    """The other end of the segment: a raw bus plus the ECU's side of the shared key."""

    def __init__(self) -> None:
        self.bus = open_bus(Segment.DMS)
        self.key = keys.load_or_create_key(keys.state_dir() / keys.CAN_KEY_NAME, length=16)
        self.ack = Sender(self.key, CanId.MRM_ACK, trip=1)
        self.veh = Sender(self.key, CanId.VEH_STATE, trip=1)

    def frames(self, can_id: int) -> list[can.Message]:
        out = []
        while (message := self.bus.recv(0)) is not None:
            if message.arbitration_id == can_id:
                out.append(message)
        return out

    def send(self, can_id: int, data: bytes) -> None:
        self.bus.send(to_message(can_id, data))

    def send_ack(self, ack: MrmAck) -> bytes:
        frame = self.ack.seal(ack.pack())
        self.send(CanId.MRM_ACK, frame)
        return frame

    def issue_nonce(self, nonce: int) -> None:
        self.send_ack(MrmAck(AckStatus.NONCE_ISSUED, ReasonCode.OK, MrmStatus.NONE, nonce))


class Clock:
    def __init__(self) -> None:
        self.t = 10.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def peer():
    peer = Peer()
    yield peer
    peer.bus.shutdown()


@pytest.fixture
def client(clock, peer):
    bus = open_bus(Segment.DMS)
    yield CanClient.open(bus, clock)
    bus.shutdown()


def test_status_goes_out_as_a_sealed_frame_the_ecu_can_open(client, peer):
    client.tick(status(S.ALERT))
    (message,) = peer.frames(CanId.DMS_STATUS)
    assert len(message.data) == FRAME_LEN
    payload = Receiver(peer.key, CanId.DMS_STATUS).open(bytes(message.data))
    assert DmsStatus.unpack(payload) == status(S.ALERT)


def test_a_restarted_client_is_not_mistaken_for_a_replay(clock, peer):
    receiver = Receiver(peer.key, CanId.DMS_STATUS)
    for _ in range(2):
        bus = open_bus(Segment.DMS)
        client = CanClient.open(bus, clock)
        client.tick(status())
        (message,) = peer.frames(CanId.DMS_STATUS)
        receiver.open(bytes(message.data))
        bus.shutdown()
    assert receiver.last.trip == 2


def test_keys_come_from_the_state_directory(client):
    directory = keys.state_dir()
    assert len((directory / keys.CAN_KEY_NAME).read_bytes()) == 16
    assert len((directory / keys.PSAP_KEY_NAME).read_bytes()) == 32


def test_poll_returns_authentic_acks_and_vehicle_states_in_order(client, peer):
    ack = MrmAck(AckStatus.ACCEPTED, ReasonCode.OK, MrmStatus.DECELERATING, 5)
    state = VehState(88.5, -1.5, 10, 0, 0)
    peer.send_ack(ack)
    peer.send(CanId.VEH_STATE, peer.veh.seal(state.pack()))
    assert client.poll() == [ack, state]
    assert client.poll() == []


def test_poll_drops_a_forged_frame(client, peer):
    forged = Sender(bytes(16), CanId.MRM_ACK, trip=9)
    ack = MrmAck(AckStatus.ACCEPTED, ReasonCode.OK, MrmStatus.DECELERATING, 0)
    peer.send(CanId.MRM_ACK, forged.seal(ack.pack()))
    assert client.poll() == []
    assert client.rejected["tag"] == 1


def test_poll_drops_a_replayed_frame(client, peer):
    frame = peer.send_ack(MrmAck(AckStatus.NONCE_ISSUED, ReasonCode.OK, MrmStatus.NONE, 1))
    peer.send(CanId.MRM_ACK, frame)
    assert len(client.poll()) == 1
    assert client.rejected["stale"] == 1


def test_poll_drops_frames_of_the_wrong_length_or_id(client, peer):
    peer.send(CanId.MRM_ACK, bytes(8))
    peer.send(CanId.ADAS_NONCE, bytes(8))
    peer.send(0x123, bytes(20))
    assert client.poll() == []
    assert client.rejected["length"] == 1
    assert sum(client.rejected.values()) == 1


def test_poll_drops_an_authentic_frame_with_an_invalid_payload(client, peer):
    peer.send(CanId.MRM_ACK, peer.ack.seal(bytes([99, 0, 0, 0, 0, 0, 0])))
    assert client.poll() == []
    assert client.rejected["payload"] == 1


def test_request_carries_a_permit_bound_to_the_issued_nonce(client, peer):
    peer.issue_nonce(0xDEADBEEF)
    client.poll()
    client.tick(status(S.MRM_REQUESTED))
    (message,) = peer.frames(CanId.MRM_REQUEST)
    request = MrmRequest.unpack(Receiver(peer.key, CanId.MRM_REQUEST).open(bytes(message.data)))
    assert request.request_type is RequestType.MRM_STOP
    assert request.decel_limit_dms2 == DECEL_CAP_DMS2
    assert request.accel_inhibit is True
    assert check_permit(peer.key, request.permit, nonce=0xDEADBEEF,
                        request_type=RequestType.MRM_STOP, decel_limit_dms2=DECEL_CAP_DMS2,
                        accel_inhibit=True)


def test_request_is_repeated_every_tick_until_the_state_changes(client, peer):
    peer.issue_nonce(7)
    client.poll()
    for _ in range(3):
        client.tick(status(S.MRM_REQUESTED))
    client.tick(status(S.DECELERATING))
    assert len(peer.frames(CanId.MRM_REQUEST)) == 3


@pytest.mark.parametrize("state", [s for s in S if s is not S.MRM_REQUESTED])
def test_no_request_outside_mrm_requested(client, peer, state):
    peer.issue_nonce(7)
    client.poll()
    client.tick(status(state))
    assert peer.frames(CanId.MRM_REQUEST) == []


def test_no_request_without_a_nonce(client, peer):
    client.tick(status(S.MRM_REQUESTED))
    assert peer.frames(CanId.MRM_REQUEST) == []
    assert not client.has_nonce


def test_no_request_with_an_expired_nonce(client, peer, clock):
    peer.issue_nonce(7)
    client.poll()
    clock.t += NONCE_LIFETIME_S + 0.01
    client.tick(status(S.MRM_REQUESTED))
    assert peer.frames(CanId.MRM_REQUEST) == []


def test_nonce_is_usable_through_its_whole_lifetime(client, peer, clock):
    peer.issue_nonce(7)
    client.poll()
    clock.t += NONCE_LIFETIME_S
    client.tick(status(S.MRM_REQUESTED))
    assert len(peer.frames(CanId.MRM_REQUEST)) == 1


def test_nonce_is_forgotten_when_the_episode_ends(client, peer):
    peer.issue_nonce(7)
    client.poll()
    client.tick(status(S.VERIFICATION))
    assert client.has_nonce
    client.tick(status(S.MONITORING))
    client.tick(status(S.MRM_REQUESTED))
    assert peer.frames(CanId.MRM_REQUEST) == []


def test_emergency_report_opens_with_the_psap_key_only(client, peer):
    blob = client.send_emergency(INFO)
    psap_key = (keys.state_dir() / keys.PSAP_KEY_NAME).read_bytes()
    assert len(blob) == SEALED_LEN
    assert open_sealed(psap_key, blob) == INFO
    with pytest.raises(SealError):
        open_sealed(bytes(32), blob)


def test_emergency_report_is_sent_three_times_one_per_tick(client, peer):
    blob = client.send_emergency(INFO)
    assert EMERGENCY_REPEATS == 3
    assert len(peer.frames(CanId.EMERGENCY_INFO)) == 1
    for _ in range(5):
        client.tick(status(S.STOPPED))
    repeats = peer.frames(CanId.EMERGENCY_INFO)
    assert len(repeats) == 2
    assert all(bytes(m.data) == blob and m.is_fd for m in repeats)


def test_event_class_never_travels_in_a_clear_frame(client, peer):
    peer.issue_nonce(7)
    client.poll()
    client.tick(status(S.MRM_REQUESTED))
    client.send_emergency(INFO)
    sent = []
    while (message := peer.bus.recv(0)) is not None:
        sent.append(message)
    assert {m.arbitration_id for m in sent} == {CanId.DMS_STATUS, CanId.MRM_REQUEST,
                                                CanId.EMERGENCY_INFO}
    for message in sent:
        if message.arbitration_id != CanId.EMERGENCY_INFO:
            assert len(message.data) == FRAME_LEN  # payload 7 bytes: no room for a report


def test_a_bus_error_while_sending_is_counted_not_raised(clock):
    class BrokenBus:
        def send(self, message):
            raise can.CanOperationError("buffer full")

        def recv(self, timeout=None):
            return None

    client = CanClient(BrokenBus(), can_key=bytes(16), psap_key=bytes(32), trip=1, clock=clock)
    client.tick(status())
    assert client.send_errors == 1


def test_wrong_key_sizes_are_refused(clock):
    with pytest.raises(ValueError):
        CanClient(None, can_key=bytes(32), psap_key=bytes(32), trip=1, clock=clock)
    with pytest.raises(ValueError):
        CanClient(None, can_key=bytes(16), psap_key=bytes(16), trip=1, clock=clock)
