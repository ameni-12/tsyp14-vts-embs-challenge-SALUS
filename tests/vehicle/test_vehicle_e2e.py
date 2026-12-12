"""The whole vehicle side on the virtual bus: a fake DMS on one segment, gateway, ECU and model
on the other, and the mock emergency centre behind the gateway."""

import asyncio
import itertools
import time

import can
import httpx
import pytest
from vehicle_fakes import FakeClock, FakeDms

from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import (
    ALERT_S,
    DECEL_CAP_DMS2,
    VERIFICATION_S,
    AckStatus,
    CanId,
    EventClass,
    Family,
    MrmStatus,
    ReasonCode,
    SystemState,
    VehFlag,
)
from cabinguard.protocol.keys import (
    CAN_KEY_NAME,
    PSAP_KEY_NAME,
    load_or_create_key,
    load_rx_trip,
    state_dir,
)
from cabinguard.protocol.messages import MrmAck, VehState
from cabinguard.protocol.sealed import EmergencyInfo, seal
from cabinguard.vehicle import node as node_module
from cabinguard.vehicle.gateway import PsapForwarder
from cabinguard.vehicle.node import build, run
from cabinguard.vehicle.psap import create_app
from cabinguard.vehicle.vehicle_model import control_app

S = SystemState
STEP_S = 0.01


class Car:
    """The vehicle side as `python -m cabinguard.vehicle` builds it, plus a DMS and two taps."""

    def __init__(self) -> None:
        self.clock = FakeClock()
        self.psap_key = load_or_create_key(state_dir() / PSAP_KEY_NAME, length=32)
        self.psap = create_app(self.psap_key, wall_clock=lambda: 1_797_000_005)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.psap))
        self.forwarder = PsapForwarder("http://127.0.0.1:8443", client=client, retry_s=0.0)
        self.side = build(clock=self.clock, forwarder=self.forwarder)
        self.dms = FakeDms(load_or_create_key(state_dir() / CAN_KEY_NAME, length=16))
        self.dms_bus = open_bus(Segment.DMS)
        self.chassis_tap = open_bus(Segment.CHASSIS)
        self.acks: list[MrmAck] = []
        self.states: list[VehState] = []
        self.chassis_ids: set[int] = set()
        self.other_on_dms: list[int] = []  # anything the gateway let through besides 0x0F1/0x2A0
        self.state = S.MONITORING
        self._steps = 0
        self.silent = False

    @property
    def model(self):
        return self.side.node.model

    @property
    def ecu(self):
        return self.side.node.ecu

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds / STEP_S)):
            if self._steps % 10 == 0 and not self.silent:  # the 100 ms heartbeat
                self.dms_bus.send(to_message(CanId.DMS_STATUS, self.dms.status(self.state)))
            self._steps += 1
            self.side.pump()
            self.clock.advance(STEP_S)
            self._listen()

    def _listen(self) -> None:
        while (msg := self.dms_bus.recv(0)) is not None:
            if msg.arbitration_id == CanId.MRM_ACK:
                self.acks.append(self.dms.open_ack(bytes(msg.data)))
            elif msg.arbitration_id == CanId.VEH_STATE:
                self.states.append(self.dms.open_veh(bytes(msg.data)))
            else:
                self.other_on_dms.append(msg.arbitration_id)
        while (msg := self.chassis_tap.recv(0)) is not None:
            self.chassis_ids.add(msg.arbitration_id)

    def hold(self, state: SystemState, seconds: float) -> None:
        self.state = state
        self.run(seconds)

    def warn(self) -> int:
        self.hold(S.MONITORING, 0.5)
        self.hold(S.ALERT, ALERT_S)
        self.hold(S.VERIFICATION, VERIFICATION_S)
        return [a for a in self.acks if a.status is AckStatus.NONCE_ISSUED][-1].nonce

    def request(self, nonce: int, **kwargs) -> MrmAck:
        self.state = S.MRM_REQUESTED
        before = len(self.acks)
        self.dms_bus.send(to_message(CanId.MRM_REQUEST, self.dms.request(nonce, **kwargs)))
        self.run(0.05)
        answers = [a for a in self.acks[before:] if a.status is not AckStatus.NONCE_ISSUED]
        assert answers, "no answer to the request"
        return answers[0]

    def close(self) -> None:
        self.side.close()
        self.dms_bus.shutdown()
        self.chassis_tap.shutdown()


@pytest.fixture
def car():
    car = Car()
    car.model.set_speed(72.0)
    car.model.set_pedals(accel_pct=13, brake_pct=0)  # roughly holds 72 km/h
    yield car
    car.close()


def flag(state: VehState, which: VehFlag) -> bool:
    return bool(state.flags & (1 << which))


async def test_incapacitation_event_ends_in_a_capped_stop_and_a_report_to_the_emergency_centre(car):
    nonce = car.warn()
    assert car.model.speed_kmh > 60.0  # nothing braked during the warning
    assert car.request(nonce).status is AckStatus.ACCEPTED

    start = len(car.states)
    car.hold(S.DECELERATING, 12.0)
    stopping = car.states[start:]
    assert stopping[-1].speed_kmh == 0.0
    drops = [a.speed_kmh - b.speed_kmh for a, b in itertools.pairwise(stopping)]
    cap_per_frame = DECEL_CAP_DMS2 / 10 * 3.6 * 0.05
    assert max(drops) <= cap_per_frame + 0.011  # 0.01 km/h wire resolution
    assert min(drops) >= -0.011  # never sped up although the accelerator is still pressed
    assert all(flag(s, VehFlag.HAZARDS_ON) for s in stopping[2:])
    assert flag(stopping[-1], VehFlag.DOORS_UNLOCKED)
    assert not any(flag(s, VehFlag.DOORS_UNLOCKED) for s in stopping if s.speed_kmh > 0)
    assert car.acks[-1].mrm_status is MrmStatus.STOPPED

    info = EmergencyInfo(EventClass.C2_SEIZURE, 91, frozenset({Family.MOTION, Family.VEHICLE}),
                         1_797_000_000, 36.8065, 10.1815, 0, 77)
    car.dms_bus.send(to_message(CanId.EMERGENCY_INFO, seal(car.psap_key, info)))
    car.hold(S.STOPPED, 0.2)
    await car.forwarder.flush()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=car.psap),
                                 base_url="http://127.0.0.1:8443") as browser:
        page = (await browser.get("/")).text
    assert "C2_SEIZURE" in page
    assert car.other_on_dms == []
    assert car.chassis_ids == {CanId.DMS_STATUS, CanId.MRM_REQUEST, CanId.MRM_ACK,
                               CanId.VEH_STATE}  # the sealed report never touched the chassis
    await car.forwarder.aclose()


def test_dms_that_skips_the_warning_is_refused_through_the_whole_stack(car):
    car.hold(S.MONITORING, 0.5)
    car.hold(S.VERIFICATION, VERIFICATION_S)
    nonce = [a for a in car.acks if a.status is AckStatus.NONCE_ISSUED][-1].nonce
    ack = car.request(nonce)
    assert (ack.status, ack.reason) == (AckStatus.REJECTED, ReasonCode.SEQUENCE_NOT_OBSERVED)
    car.hold(S.MONITORING, 2.0)
    assert car.model.speed_kmh > 60.0
    assert not car.model.hazards_on


def test_forged_requests_injected_on_the_dms_segment_never_brake_or_lock_out(car):
    attacker = open_bus(Segment.DMS)
    try:
        car.hold(S.MONITORING, 0.3)
        for i in range(300):  # three seconds of flooding
            attacker.send(to_message(CanId.MRM_REQUEST, bytes([i % 256]) * 20))
            attacker.send(to_message(0x7DF, b"\x02\x10\x03"))
            attacker.send(can.Message(arbitration_id=CanId.MRM_REQUEST, data=bytes(20),
                                      is_extended_id=True, is_fd=True))
            car.run(STEP_S)
    finally:
        attacker.shutdown()
    counters = car.side.gateway.snapshot()
    assert counters["dms_to_chassis.dropped.rate"] > 200
    assert counters["dms_to_chassis.dropped.unlisted_id"] == 300
    assert counters["dms_to_chassis.dropped.frame_type"] == 300
    assert car.ecu.counts["BAD_TAG"] > 0
    assert not car.ecu.distrusted
    assert not car.ecu.command.active
    assert car.model.speed_kmh > 60.0
    # the safety function still works for the genuine DMS afterwards
    assert car.request(car.warn()).status is AckStatus.ACCEPTED


def test_lookalike_request_injected_on_the_chassis_itself_is_dropped_by_the_ecu(car):
    nonce = car.warn()
    genuine = car.dms.request(nonce)  # right key, right permit, wrong kind of frame
    insider = open_bus(Segment.CHASSIS)
    try:
        insider.send(can.Message(arbitration_id=CanId.MRM_REQUEST, data=genuine,
                                 is_extended_id=True, is_fd=True))
        insider.send(can.Message(arbitration_id=CanId.MRM_REQUEST, is_extended_id=False,
                                 is_remote_frame=True, dlc=8))
        car.run(0.1)
    finally:
        insider.shutdown()
    assert car.ecu.counts["frame_type"] == 2
    assert not car.ecu.command.active
    assert car.model.speed_kmh > 60.0


def test_dms_silence_is_flagged_and_the_car_keeps_driving(car):
    car.hold(S.MONITORING, 0.5)
    car.silent = True
    car.run(5.0)
    assert car.ecu.dms_lost
    assert any(a.reason is ReasonCode.DMS_LOST for a in car.acks)
    assert car.model.speed_kmh > 60.0
    assert not car.model.hazards_on


async def test_cancel_pressed_through_the_control_api_ends_the_stop(car):
    assert car.request(car.warn()).status is AckStatus.ACCEPTED
    car.hold(S.DECELERATING, 2.0)
    slowed = car.model.speed_kmh
    assert slowed < 60.0
    api = control_app(car.model, status=car.side.status)
    transport = httpx.ASGITransport(app=api, client=("127.0.0.1", 50002))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8442") as driver:
        assert (await driver.post("/cancel")).status_code == 200
        car.hold(S.OVERRIDE, 1.0)
        status = (await driver.get("/status")).json()
    assert car.acks[-1].mrm_status is MrmStatus.CANCELLED
    assert not car.model.hazards_on
    assert car.model.speed_kmh > slowed - 1.0  # the driver's accelerator works again
    assert status["ecu"]["mrm_status"] == "CANCELLED"
    assert status["ecu"]["counts"]["cancelled"] == 1
    assert status["gateway"]["dms_to_chassis.forwarded"] > 0


def test_vehicle_state_reaches_the_dms_sealed_at_20_hz(car):
    car.hold(S.MONITORING, 1.0)
    assert 19 <= len(car.states) <= 21
    assert car.states[-1].accel_pct == 13
    assert car.states[-1].speed_kmh == pytest.approx(72.0, abs=2.0)


def test_ecu_remembers_the_dms_trip_across_a_restart(car):
    car.hold(S.MONITORING, 0.3)
    assert load_rx_trip("ecu-status") == 1
    recorded = car.dms.status(S.MONITORING)  # an attacker's recording from this trip
    car.side.close()
    restarted = build(clock=car.clock)
    try:
        restarted.node.ecu.on_frame(CanId.DMS_STATUS, recorded)
        assert restarted.node.ecu.counts["status_stale"] == 1
        fresh = FakeDms(car.dms.key, trip=2).status(S.MONITORING)
        restarted.node.ecu.on_frame(CanId.DMS_STATUS, fresh)
        assert restarted.node.ecu.counts["status_stale"] == 1
    finally:
        restarted.close()
        car.side = build(clock=car.clock)  # something for the fixture to close


class BrokenBus:
    """A bus whose receive path fails, as the UDP backend does on a datagram it cannot parse."""

    def __init__(self) -> None:
        self.failures = 3

    def recv(self, timeout=None):
        if self.failures:
            self.failures -= 1
            raise can.CanOperationError("could not unpack received message")

    def send(self, msg, timeout=None):
        raise can.CanOperationError("bus is down")

    def shutdown(self) -> None:
        pass


def test_node_and_gateway_survive_bus_errors(car):
    car.side.node._bus = BrokenBus()
    car.side.gateway._dms_bus = BrokenBus()
    car.run(0.2)
    assert car.side.node.bus_errors >= 3
    assert car.side.gateway.snapshot()["dms_to_chassis.dropped.bus_error"] == 3


async def test_run_loop_keeps_everything_moving_in_real_time(monkeypatch):
    side = build()
    dms_bus = open_bus(Segment.DMS)
    dms = FakeDms(load_or_create_key(state_dir() / CAN_KEY_NAME, length=16))
    stop = asyncio.Event()
    task = asyncio.create_task(run(side, stop=stop))
    try:
        started = time.monotonic()
        states = []
        while len(states) < 5 and time.monotonic() - started < 5.0:
            await asyncio.sleep(0.02)
            while (msg := dms_bus.recv(0)) is not None:
                if msg.arbitration_id == CanId.VEH_STATE:
                    states.append(dms.open_veh(bytes(msg.data)))
        assert len(states) >= 5
    finally:
        stop.set()
        await asyncio.wait_for(task, 2.0)
        side.close()
        dms_bus.shutdown()


def test_main_module_builds_on_the_same_wiring():
    from cabinguard.vehicle import __main__ as entry

    assert entry.build is node_module.build
    assert callable(entry.main)
