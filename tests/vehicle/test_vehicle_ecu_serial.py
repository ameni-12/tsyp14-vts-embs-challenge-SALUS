"""The laptop side of the ECU board: a pipe for frames, never a source of brake commands."""

import itertools

import can
import httpx
import pytest
from vehicle_board import KEY, FakeBoard
from vehicle_fakes import OTHER_KEY, FakeClock, FakeDms

from cabinguard.boards.link import Msg, PortError, SerialPort, ecu_key_check
from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import CanId, MrmStatus, VehFlag
from cabinguard.protocol.keys import (
    CAN_KEY_NAME,
    load_or_create_key,
    load_rx_trip,
    next_trip,
    state_dir,
)
from cabinguard.vehicle.ecu import AdasEcu
from cabinguard.vehicle.ecu_serial import BOARD_TIMEOUT_S, SerialEcu
from cabinguard.vehicle.node import VehicleNode, build
from cabinguard.vehicle.vehicle_model import WiredCancel, control_app

FRAME = bytes(range(100, 120))


class Rig:
    def __init__(self, board: FakeBoard | None = None, *, first_trip: int = 1) -> None:
        self.clock = FakeClock()
        self.board = board or FakeBoard()
        self._trips = itertools.count(first_trip)
        self.trips_taken = 0
        self.floors = {"ecu-status": 0, "ecu-request": 0}
        self.saved: dict[str, int] = {}
        self.opens = 0
        self.ecu = SerialEcu(self.open, key_check=ecu_key_check(KEY), next_ack_trip=self.next_trip,
                             rx_floor=self.floors.__getitem__,
                             save_rx_floor=self.saved.__setitem__, clock=self.clock)
        self.frames: list[tuple[int, bytes]] = []

    def open(self) -> SerialPort:
        self.opens += 1
        return self.board.cable.open()

    def next_trip(self) -> int:
        self.trips_taken += 1
        return next(self._trips)

    def step(self, n: int = 1, seconds: float = 0.005) -> None:
        for _ in range(n):
            self.clock.advance(seconds)
            self.board.cable.settle()
            self.frames += self.ecu.tick()
            self.board.pump()

    def connect(self) -> "Rig":
        self.step(4)
        assert self.ecu.ready, self.ecu.problem
        return self

    def braking(self) -> "Rig":
        self.board.state(stop=True, decel=25, mrm=MrmStatus.DECELERATING)
        self.step()
        assert self.ecu.command.active
        return self


# --- start-up -----------------------------------------------------------------------------------

def test_bridge_starts_the_board_on_a_fresh_trip_with_the_remembered_floors():
    rig = Rig(first_trip=7)
    rig.floors.update({"ecu-status": 4, "ecu-request": 3})
    assert not rig.ecu.ready
    rig.connect()
    assert rig.board.starts == [(7, 4, 3)]
    assert rig.ecu.problem is None and rig.trips_taken == 1


def test_nothing_is_commanded_before_the_board_has_reported():
    rig = Rig()
    assert not rig.ecu.command.active and rig.ecu.mrm_status is MrmStatus.NONE
    rig.connect()
    assert not rig.ecu.command.active  # running, but no state yet
    assert not rig.ecu.dms_seen and not rig.ecu.cancel_pressed


@pytest.mark.parametrize("change, words", [
    ({"key_check": ecu_key_check(OTHER_KEY)}, "different bus key"),
    ({"provisioned": False}, "provision"),
    ({"board": 2}, "sensor board"),
    ({"fault": 1}, "SELF_TEST"),
])
def test_a_board_that_cannot_be_trusted_is_never_started(change, words):
    rig = Rig()
    vars(rig.board).update(change)
    rig.step(400)  # two seconds
    assert not rig.ecu.ready and rig.board.starts == []
    assert words in rig.ecu.problem
    assert rig.trips_taken == 0
    rig.board.state(stop=True, decel=25, mrm=1)
    rig.step()
    assert not rig.ecu.command.active


def test_the_key_never_reaches_the_bridge_or_the_wire():
    rig = Rig().connect()
    assert KEY not in repr(vars(rig.ecu)).encode() and KEY.hex() not in repr(vars(rig.ecu))
    assert not any(isinstance(v, bytes) and len(v) >= 16 for v in vars(rig.ecu).values())


def test_bridge_catches_up_with_a_board_a_few_trips_ahead():
    rig = Rig(FakeBoard(ack_trip=5))
    rig.step(8)
    assert rig.ecu.ready and rig.board.ack_trip == 6


def test_a_board_far_ahead_is_reported_not_chased():
    rig = Rig(FakeBoard(ack_trip=60000))
    rig.step(2000)
    assert not rig.ecu.ready
    assert "60000" in rig.ecu.problem and rig.trips_taken <= 64


def test_a_running_board_that_refuses_a_restart_is_joined_as_it_is():
    # The laptop process restarted while the board was stopping the car.
    board = FakeBoard(ack_trip=9)
    board.running, board.refuse_start_with = True, 4
    rig = Rig(board, first_trip=10)
    rig.step(4)
    assert rig.ecu.ready and board.ack_trip == 9
    rig.braking()


def test_a_rebooted_board_is_started_again_on_a_newer_trip():
    rig = Rig().connect().braking()
    rig.board.reboot()
    rig.step(3)
    assert rig.board.starts == [(1, 0, 0), (2, 0, 0)] and rig.ecu.ready
    assert not rig.ecu.command.active  # the stop died with the board's power


def test_trips_the_board_accepted_are_remembered_on_the_laptop():
    rig = Rig().connect()
    assert rig.saved == {}
    rig.board.status_trip, rig.board.request_trip = 12, 11
    rig.board.info()
    rig.step()
    assert rig.saved == {"ecu-status": 12, "ecu-request": 11}


# --- frames -------------------------------------------------------------------------------------

def test_dms_frames_reach_the_board_unchanged():
    rig = Rig().connect()
    assert rig.ecu.on_message(to_message(CanId.DMS_STATUS, FRAME)) == []
    assert rig.ecu.on_message(to_message(CanId.MRM_REQUEST, FRAME[::-1])) == []
    assert rig.ecu.on_message(to_message(CanId.DMS_STATUS, FRAME[:5])) == []  # as it was sent
    rig.step()
    assert rig.board.can_in == [(0x1A0, FRAME), (0x0F0, FRAME[::-1]), (0x1A0, FRAME[:5])]


def test_only_the_two_dms_messages_are_forwarded():
    rig = Rig().connect()
    for can_id in (CanId.MRM_ACK, CanId.VEH_STATE, CanId.EMERGENCY_INFO, 0x123, 0x7FF):
        rig.ecu.on_message(to_message(can_id, FRAME))
    rig.step()
    assert rig.board.can_in == []


def test_lookalike_frames_are_dropped_and_counted():
    rig = Rig().connect()
    rig.ecu.on_message(can.Message(arbitration_id=0x1A0, data=FRAME, is_extended_id=True,
                                   is_fd=True))
    rig.ecu.on_message(can.Message(arbitration_id=0x0F0, is_remote_frame=True,
                                   is_extended_id=False))
    rig.step()
    assert rig.board.can_in == [] and rig.ecu.counts["frame_type"] == 2


def test_only_acknowledgements_come_back_from_the_board():
    rig = Rig().connect()
    rig.board.send(Msg.CAN_OUT, b"\x00\xf1" + FRAME)
    rig.board.send(Msg.CAN_OUT, b"\x00\xf0" + FRAME)  # a board may not speak as the DMS
    rig.board.send(Msg.CAN_OUT, b"\x02\xa0" + FRAME)  # nor as the vehicle
    rig.board.send(Msg.CAN_OUT, b"\x00\xf1" + FRAME[:19])
    rig.board.send(Msg.CAN_OUT, b"\x00\xf1" + FRAME + b"\x00")
    rig.step()
    assert rig.frames == [(0x0F1, FRAME)]
    assert rig.ecu.counts["board_bad_packet"] == 4


def test_nothing_is_forwarded_to_a_board_that_is_not_started():
    rig = Rig()
    rig.board.provisioned = False
    rig.step(4)
    rig.ecu.on_message(to_message(CanId.DMS_STATUS, FRAME))
    rig.ecu.on_vehicle(speed_kmh=50, accel_pct=0, brake_pct=0, steering_deg=0, cancel=False)
    rig.step()
    assert rig.board.can_in == [] and rig.board.vehicle == []


# --- the brake command and the driver's controls -------------------------------------------------

def test_the_brake_command_is_the_boards_and_is_capped_again_here():
    rig = Rig().connect()
    rig.board.state(stop=True, decel=18, mrm=MrmStatus.DECELERATING)
    rig.step()
    assert rig.ecu.command.active and rig.ecu.command.decel_ms2 == pytest.approx(1.8)
    assert rig.ecu.mrm_status is MrmStatus.DECELERATING
    rig.board.state(stop=True, decel=200, mrm=MrmStatus.DECELERATING)
    rig.step()
    assert rig.ecu.command.decel_ms2 == pytest.approx(2.5)
    rig.board.state(stop=False, mrm=MrmStatus.CANCELLED, cancel=True)
    rig.step()
    assert not rig.ecu.command.active and rig.ecu.cancel_pressed
    assert rig.ecu.mrm_status is MrmStatus.CANCELLED


def test_the_boards_trust_state_is_shown():
    rig = Rig().connect()
    rig.board.state(distrusted=True, dms_lost=True, failures=3)
    rig.board.send(Msg.COUNTS, b"".join(n.to_bytes(2, "big") for n in range(16)))
    rig.step()
    assert rig.ecu.distrusted and rig.ecu.dms_lost and rig.ecu.failure_count == 3
    assert rig.ecu.dms_seen
    assert rig.ecu.counts["BAD_TAG"] == 1 and rig.ecu.counts["BAD_PERMIT"] == 3
    assert rig.ecu.counts["status_stale"] == 11 and rig.ecu.counts["cancelled"] == 15


@pytest.mark.parametrize("body", [
    bytes([0x21, 25, 1, 0]),  # an unknown flag
    bytes([0x01, 25, 4, 0]),  # an unknown MRM status
    bytes([0x01, 25, 1]),
    bytes([0x01, 25, 1, 0, 0]),
    bytes([0x01, 25, 0, 0]),  # braking while reporting no manoeuvre
])
def test_a_state_report_that_makes_no_sense_changes_nothing(body):
    rig = Rig().connect()
    rig.board.send(Msg.STATE, body)
    rig.step()
    assert not rig.ecu.command.active and rig.ecu.counts["board_bad_packet"] == 1


def test_a_silent_board_stops_the_braking_it_asked_for():
    rig = Rig().connect().braking()
    rig.board.silent = True
    rig.step(round(BOARD_TIMEOUT_S / 0.005) - 2)
    assert rig.ecu.command.active
    rig.step(4)
    assert not rig.ecu.command.active and not rig.ecu.ready
    assert rig.ecu.counts["board_lost"] == 1 and "silent" in rig.ecu.problem
    rig.board.silent = False  # it was only the cable: the board is still running its stop
    for _ in range(200):
        rig.step()
        if rig.ecu.ready:
            break
    assert rig.ecu.ready and not rig.ecu.command.active  # joined again; no stale command
    rig.board.state(stop=True, decel=25, mrm=MrmStatus.DECELERATING)
    rig.step()
    assert rig.ecu.command.active and rig.board.starts == [(1, 0, 0)]


def test_the_laptop_never_tells_the_board_that_cancel_was_pressed():
    rig = Rig().connect()
    rig.ecu.on_vehicle(speed_kmh=72.5, accel_pct=13, brake_pct=4, steering_deg=-12.3, cancel=True)
    rig.step()
    assert rig.board.vehicle == [bytes.fromhex("1c52 ff85 0d 04")]
    assert not rig.ecu.cancel_pressed and rig.board.other == []


def test_vehicle_signals_are_sent_fifty_times_a_second_and_clamped():
    rig = Rig().connect()
    for _ in range(200):  # one second in 5 ms steps
        rig.ecu.on_vehicle(speed_kmh=300.0, accel_pct=250, brake_pct=-3, steering_deg=9000.0,
                           cancel=False)
        rig.step()
    assert 45 <= len(rig.board.vehicle) <= 51
    assert set(rig.board.vehicle) == {bytes.fromhex("61a8 1c20 64 00")}
    rig.ecu.on_vehicle(speed_kmh=float("nan"), accel_pct=0, brake_pct=0, steering_deg=0.0,
                       cancel=False)  # never sent: the board keeps the last good values
    rig.step(10)
    assert set(rig.board.vehicle) == {bytes.fromhex("61a8 1c20 64 00")}


# --- a bad line ---------------------------------------------------------------------------------

def test_noise_and_lost_bytes_cost_single_packets_only():
    rig = Rig().connect()
    rig.board.cable.write(b"\xff\x00garbage\x00\x13\x37")
    rig.board.send(Msg.CAN_OUT, b"\x00\xf1" + FRAME)
    wire = bytearray(b"\x00\x18\x84")  # the start of a packet that never finishes
    rig.board.cable.write(bytes(wire))
    rig.board.state(stop=True, decel=25, mrm=1)
    rig.board.send(0x99, b"unknown message types are ignored")
    rig.step()
    assert rig.frames == [(0x0F1, FRAME)] and rig.ecu.command.active


def test_unplugging_is_survived_and_the_board_is_found_again():
    rig = Rig().connect().braking()
    rig.board.cable.unplug()
    rig.ecu.on_message(to_message(CanId.DMS_STATUS, FRAME))
    rig.ecu.on_vehicle(speed_kmh=50, accel_pct=0, brake_pct=0, steering_deg=0, cancel=False)
    for _ in range(3):
        rig.clock.advance(0.005)
        assert rig.ecu.tick() == []
    assert not rig.ecu.command.active and not rig.ecu.ready and "port" in rig.ecu.problem
    opens = rig.opens
    rig.board = FakeBoard(ack_trip=1)
    rig.step(400)  # two seconds: found again, without hammering the port
    assert rig.ecu.ready and rig.board.starts == [(2, 0, 0)]
    assert 1 <= rig.opens - opens <= 3


def test_a_port_that_is_not_there_yet_is_waited_for():
    rig = Rig()
    path, rig.board.cable.path = rig.board.cable.path, "/dev/does-not-exist"
    rig.step(300)
    assert not rig.ecu.ready and "cannot open" in rig.ecu.problem and rig.opens <= 3
    rig.board.cable.path = path
    rig.step(300)
    assert rig.ecu.ready


# --- in the vehicle node ------------------------------------------------------------------------

class Car:
    """A vehicle node whose ECU is the (fake) board, on a chassis bus the test also listens on."""

    def __init__(self) -> None:
        self.rig = Rig()
        self.bus, self.tap = open_bus(Segment.CHASSIS), open_bus(Segment.CHASSIS)
        self.node = VehicleNode(KEY, self.bus, ack_trip=1, state_trip=1, clock=self.rig.clock,
                                ecu=self.rig.ecu)
        self.node.model.set_speed(72.0)
        self.node.model.set_pedals(accel_pct=20, brake_pct=0)
        self.dms = FakeDms()

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds / 0.005)):
            self.rig.clock.advance(0.005)
            self.rig.board.cable.settle()
            self.node.step()
            self.rig.board.pump()

    def close(self) -> None:
        self.bus.shutdown()
        self.tap.shutdown()


@pytest.fixture
def car():
    car = Car()
    yield car
    car.close()


def test_the_node_takes_the_board_as_its_ecu_and_the_car_obeys_it(car):
    car.run(0.05)
    assert car.node.ecu is car.rig.ecu and car.rig.ecu.ready
    car.tap.send(to_message(CanId.DMS_STATUS, FRAME))
    car.tap.send(to_message(CanId.VEH_STATE, FRAME))
    car.rig.board.send(Msg.CAN_OUT, b"\x00\xf1" + FRAME[::-1])
    car.run(0.05)
    assert car.rig.board.can_in == [(0x1A0, FRAME)]
    assert int.from_bytes(car.rig.board.vehicle[-1][:2], "big") == pytest.approx(7200, abs=30)
    seen = []
    while (msg := car.tap.recv(0)) is not None:
        seen.append((msg.arbitration_id, bytes(msg.data)))
    assert (0x0F1, FRAME[::-1]) in seen and {i for i, _ in seen} == {0x0F1, 0x2A0}

    car.rig.board.state(stop=True, decel=25, mrm=MrmStatus.DECELERATING)
    car.run(1.0)
    assert car.node.model.speed_kmh == pytest.approx(72.0 - 2.5 * 3.6, abs=0.5)
    assert car.node.model.hazards_on
    assert car.node.status()["mrm_status"] == "DECELERATING"
    assert car.node.status()["board"] == {"ready": True, "problem": None, "ack_trip": 1}


def test_cancel_is_the_boards_button_and_nothing_else(car):
    car.run(0.05)
    with pytest.raises(WiredCancel):
        car.node.model.press_cancel()  # the laptop has no cancel button in this mode
    car.run(0.1)
    assert not car.node.model.cancel_pressed
    assert all(body[4:] == b"\x14\x00" and len(body) == 6 for body in car.rig.board.vehicle)
    car.rig.board.state(cancel=True)
    car.run(0.1)
    assert car.node.model.cancel_pressed
    states = []
    while (msg := car.tap.recv(0)) is not None:
        if msg.arbitration_id == CanId.VEH_STATE:
            states.append(car.dms.open_veh(bytes(msg.data)))
    assert states[-1].flags & (1 << VehFlag.CANCEL_PRESSED)


async def test_the_control_api_refuses_cancel_when_the_button_is_wired(car):
    transport = httpx.ASGITransport(app=control_app(car.node.model), client=("127.0.0.1", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        answer = await client.post("/cancel")
        assert answer.status_code == 409 and "board" in answer.json()["detail"]
        assert (await client.post("/speed", json={"kmh": 50})).status_code == 200
    assert not car.node.model.cancel_pressed


def test_without_a_board_the_node_is_the_python_ecu_as_before():
    bus = open_bus(Segment.CHASSIS)
    node = VehicleNode(KEY, bus, ack_trip=1, state_trip=1)
    assert isinstance(node.ecu, AdasEcu) and "board" not in node.status()
    node.model.press_cancel()
    node.step()
    bus.shutdown()


def test_build_puts_the_board_in_place_of_the_python_ecu_only_when_asked():
    board = FakeBoard(load_or_create_key(state_dir() / CAN_KEY_NAME, length=16))
    side = build(ecu_serial=board.cable.path)
    try:
        assert isinstance(side.node.ecu, SerialEcu)
        for _ in range(4):
            board.cable.settle()
            side.pump()
            board.pump()
        # The trips come from the same counters the Python ECU uses.
        assert side.node.ecu.ready and board.starts == [(1, 0, 0)]
        assert next_trip("ecu-ack") == 2
        board.status_trip = 5
        board.info()
        board.cable.settle()
        side.pump()
        assert load_rx_trip("ecu-status") == 5
        with pytest.raises(WiredCancel):
            side.node.model.press_cancel()
        with pytest.raises(PortError):
            board.cable.open()  # the port is the bridge's alone while it runs
    finally:
        side.close()
    board.cable.open().close()  # and free again once the vehicle side is closed
    side = build()
    try:
        assert isinstance(side.node.ecu, AdasEcu)
    finally:
        side.close()


def test_the_entry_point_takes_the_port_as_an_option(monkeypatch):
    from cabinguard.vehicle import __main__ as entry

    assert entry.build_parser().parse_args([]).ecu_serial is None
    assert entry.build_parser().parse_args(["--ecu-serial", "/dev/ttyUSB0"]).ecu_serial == (
        "/dev/ttyUSB0")
    built = []

    def fake_build(**kwargs):
        built.append(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr(entry, "build", fake_build)
    with pytest.raises(RuntimeError, match="stop here"):
        entry.main(["--ecu-serial", "/dev/ttyUSB7"])
    with pytest.raises(RuntimeError, match="stop here"):
        entry.main([])
    assert built == [{"ecu_serial": "/dev/ttyUSB7"}, {"ecu_serial": None}]
