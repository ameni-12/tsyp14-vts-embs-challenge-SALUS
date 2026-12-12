"""The optional ICSim mirror. Frame layouts follow ICSim's icsim.c defaults:
speed 0x244 bytes 3-4 (km/h x 100, big endian), signals 0x188 byte 0 (1 left, 2 right),
doors 0x19B byte 2 (bits 1 2 4 8, set = locked)."""

from vehicle_fakes import FakeClock

from cabinguard.protocol.bus import to_message
from cabinguard.vehicle import icsim
from cabinguard.vehicle.ecu import StopCommand
from cabinguard.vehicle.icsim import IcsimMirror
from cabinguard.vehicle.node import build
from cabinguard.vehicle.vehicle_model import VehicleModel

STOP = StopCommand(True, 2.5)


def frames_at(mirror: IcsimMirror, model: VehicleModel) -> dict[int, bytes]:
    return dict(mirror.poll(model))


def test_speed_is_sent_as_icsim_reads_it():
    model = VehicleModel(speed_kmh=72.5)
    speed = frames_at(IcsimMirror(clock=FakeClock()), model)[0x244]
    assert len(speed) >= 5
    assert int.from_bytes(speed[3:5], "big") == 7250


def test_doors_are_locked_while_driving_and_unlocked_after_the_stop():
    clock, model = FakeClock(), VehicleModel(speed_kmh=3.0)
    mirror = IcsimMirror(clock=clock)
    assert frames_at(mirror, model)[0x19B][2] == 0x0F
    for _ in range(100):
        model.step(0.01, STOP)
    clock.advance(0.2)
    assert model.doors_unlocked
    assert frames_at(mirror, model)[0x19B][2] == 0x00


def test_hazards_blink_both_indicators_and_are_dark_otherwise():
    clock, model = FakeClock(), VehicleModel(speed_kmh=50.0)
    mirror = IcsimMirror(clock=clock)
    assert frames_at(mirror, model)[0x188][0] == 0
    model.step(0.01, STOP)
    seen = set()
    for _ in range(20):
        clock.advance(0.1)
        seen.add(frames_at(mirror, model)[0x188][0])
    assert seen == {0, 3}


def test_mirror_sends_at_10_hz_in_classic_frames():
    clock, model = FakeClock(), VehicleModel()
    mirror = IcsimMirror(clock=clock)
    sent = []
    for _ in range(100):  # one second in 10 ms steps
        sent += mirror.poll(model)
        clock.advance(0.01)
    assert 27 <= len(sent) <= 33  # three IDs, ten times
    for can_id, data in sent:
        msg = to_message(can_id, data)
        assert not msg.is_fd
        assert len(data) <= 8


def test_mirror_is_only_enabled_on_socketcan_and_on_request(monkeypatch):
    monkeypatch.setenv("CABINGUARD_ICSIM", "1")
    assert not icsim.enabled()  # the tests run on the virtual backend
    monkeypatch.setenv("CABINGUARD_BUS", "udp")
    assert not icsim.enabled()
    monkeypatch.setenv("CABINGUARD_BUS", "socketcan")
    assert icsim.enabled()
    monkeypatch.delenv("CABINGUARD_ICSIM")
    assert not icsim.enabled()


def test_vehicle_side_has_no_mirror_unless_enabled(monkeypatch):
    monkeypatch.setenv("CABINGUARD_ICSIM", "1")
    side = build()
    try:
        assert side.node.mirror is None
    finally:
        side.close()


def test_node_puts_mirror_frames_on_the_chassis_bus():
    from cabinguard.protocol.bus import Segment, open_bus

    side = build()
    tap = open_bus(Segment.CHASSIS)
    try:
        side.node.mirror = IcsimMirror()
        side.node.model.set_speed(33.0)
        side.pump()
        seen = {}
        while (msg := tap.recv(0)) is not None:
            seen[msg.arbitration_id] = bytes(msg.data)
        assert int.from_bytes(seen[0x244][3:5], "big") == 3300
        assert {0x188, 0x19B} <= set(seen)
        assert side.gateway.snapshot().get("chassis_to_dms.dropped.unlisted_id") == 3
    finally:
        tap.shutdown()
        side.close()
