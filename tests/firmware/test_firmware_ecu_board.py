"""The laptop bridge against the ECU firmware itself (host build), over pseudo-terminals.

Real time: a warning sequence takes four seconds, as on the road.
"""

import sys
import time
from pathlib import Path

import pytest
from firmware_bench import Simulator, Wire

sys.path.insert(0, str(Path(__file__).parents[1] / "vehicle"))

from vehicle_fakes import OTHER_KEY, FakeDms

from cabinguard.boards.link import Board, SerialPort, ecu_key_check, encode
from cabinguard.boards.provision import ProvisionError, provision
from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import AckStatus, CanId, MrmStatus, SystemState
from cabinguard.protocol.keys import CAN_KEY_NAME, load_or_create_key, next_trip, state_dir
from cabinguard.protocol.secure_frame import FrameError
from cabinguard.vehicle import ecu_serial
from cabinguard.vehicle.node import VehicleNode

S = SystemState
STEP_S = 0.005


class Bench:
    def __init__(self, firmware: Path, tmp_path: Path) -> None:
        self.key = load_or_create_key(state_dir() / CAN_KEY_NAME, length=16)
        self.wire = Wire()
        self.sim = Simulator(firmware / "ecu_sim", self.wire, tmp_path / "ecu.flash")
        self.bus = self.tap = self.node = None
        self.dms = FakeDms(self.key, trip=next_trip("dms-test"))
        self.acks = []
        self.sent: list[tuple[int, bytes]] = []
        self.state: SystemState | None = S.MONITORING
        self._steps = 0

    def provision(self, key: bytes | None = None, **kwargs) -> None:
        port = SerialPort.open(self.wire.laptop_path)
        try:
            provision(port, Board.ECU, key or self.key, say=lambda line: None, **kwargs)
        finally:
            port.close()

    def start_car(self) -> None:
        self.bus, self.tap = open_bus(Segment.CHASSIS), open_bus(Segment.CHASSIS)
        self.node = VehicleNode(self.key, self.bus, ack_trip=0, state_trip=1,
                                ecu=ecu_serial.connect(self.wire.laptop_path, self.key))
        self.node.model.set_speed(72.0)
        self.node.model.set_pedals(accel_pct=20, brake_pct=0)

    @property
    def ecu(self):
        return self.node.ecu

    def send(self, can_id: int, frame: bytes) -> None:
        self.sent.append((int(can_id), frame))
        self.tap.send(to_message(can_id, frame))

    def run(self, seconds: float, state: SystemState | None = None) -> None:
        """The DMS heartbeat every 100 ms (state None: a silent DMS) and the node every 5 ms."""
        if state is not None:
            self.state = state
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self._steps % 20 == 0 and self.state is not None:
                self.send(CanId.DMS_STATUS, self.dms.status(self.state))
            self._steps += 1
            self.node.step()
            while (msg := self.tap.recv(0)) is not None:
                if msg.arbitration_id == CanId.MRM_ACK:
                    try:
                        self.acks.append(self.dms.open_ack(bytes(msg.data)))
                    except FrameError:
                        pass
            time.sleep(STEP_S)

    def until(self, condition, timeout_s: float = 3.0) -> None:
        end = time.monotonic() + timeout_s
        while not condition() and time.monotonic() < end:
            self.run(0.02)
        assert condition()

    def warn(self) -> int:
        self.run(0.5, S.MONITORING)
        self.run(1.6, S.ALERT)
        self.run(2.6, S.VERIFICATION)
        issued = [a for a in self.acks if a.status is AckStatus.NONCE_ISSUED]
        assert issued, "the board issued no nonce"
        return issued[-1].nonce

    def verdict(self, frame: bytes):
        before = len(self.acks)
        self.send(CanId.MRM_REQUEST, frame)
        self.run(0.15, S.MRM_REQUESTED)
        return [a for a in self.acks[before:] if a.status is not AckStatus.NONCE_ISSUED]

    def close(self) -> str:
        for bus in (self.bus, self.tap):
            if bus is not None:
                bus.shutdown()
        if self.node is not None:
            self.node.ecu.close()
        out = self.sim.power_off() if self.sim.proc.poll() is None else ""
        self.wire.close()
        return out


@pytest.fixture
def bench(firmware, tmp_path):
    bench = Bench(firmware, tmp_path)
    yield bench
    bench.close()


def test_stop_forgery_replay_and_the_wired_cancel_on_the_real_firmware(bench):
    bench.provision()
    bench.start_car()
    bench.until(lambda: bench.ecu.ready)
    bench.run(0.3)
    assert bench.ecu.dms_seen and not bench.ecu.dms_lost and not bench.ecu.command.active

    # A request with the right key but no warning before it: refused, the car keeps driving.
    answers = bench.verdict(bench.dms.request(0x12345678))
    assert answers and answers[-1].status is AckStatus.REJECTED
    assert not bench.ecu.command.active

    nonce = bench.warn()
    # Forged requests for the nonce just issued: a flipped tag bit, and another key entirely.
    good = bench.dms.request(nonce)
    forged = good[:-1] + bytes([good[-1] ^ 1])
    bench.send(CanId.MRM_REQUEST, forged)
    bench.send(CanId.MRM_REQUEST, FakeDms(OTHER_KEY, trip=99).request(nonce))
    bench.run(0.1)
    assert not bench.ecu.command.active

    # `good` was sealed before the forgeries but never sent, so it is still fresh.
    answers = bench.verdict(good)
    assert answers and answers[0].status is AckStatus.ACCEPTED, answers
    assert bench.ecu.command.active and bench.ecu.command.decel_ms2 == pytest.approx(2.5)
    assert bench.ecu.mrm_status is MrmStatus.DECELERATING
    speed = bench.node.model.speed_kmh
    bench.run(1.0, S.DECELERATING)
    assert bench.node.model.speed_kmh == pytest.approx(speed - 2.5 * 3.6, abs=1.5)

    # The recorded request played again changes nothing and is counted as stale.
    bench.send(CanId.MRM_REQUEST, good)
    bench.run(0.1)
    assert bench.ecu.command.active

    # The laptop cannot cancel; the button on the board can.
    with pytest.raises(Exception, match="wired"):
        bench.node.model.press_cancel()
    bench.run(0.2)
    assert bench.ecu.command.active
    bench.sim.press_button()
    bench.until(lambda: not bench.ecu.command.active, 1.0)
    assert bench.ecu.mrm_status is MrmStatus.CANCELLED

    # A DMS that falls silent lights the status LED and brakes nothing.
    bench.run(0.6, S.MONITORING)
    bench.state = None
    bench.run(0.6)
    assert bench.ecu.dms_lost and not bench.ecu.command.active
    bench.run(1.2)  # the counters arrive once a second
    counts = bench.ecu.counts
    assert counts["BAD_TAG"] == 2 and counts["STALE"] == 1 and counts["OK"] == 1
    assert counts["cancelled"] == 1 and counts["dms_lost"] == 1 and not bench.ecu.distrusted

    leds = bench.close().splitlines()
    assert "leds status=0 brake=1" in leds  # braking with a healthy heartbeat
    assert leds[-1] == "leds status=1 brake=0"  # heartbeat lost, not braking


def test_a_stop_still_happens_over_a_line_that_loses_bytes(bench):
    bench.provision()
    bench.start_car()
    bench.until(lambda: bench.ecu.ready)
    bench.wire.lose_every = 401  # about one packet in fifteen
    bench.wire.to_laptop(b"\x00\xff\xfe line noise \x00")
    bench.wire.to_board(b"\x00\x05 more of it")
    for _ in range(3):  # as a DMS does: warn again if the warning was not seen whole
        issued = sum(a.status is AckStatus.NONCE_ISSUED for a in bench.acks)
        bench.run(0.5, S.MONITORING)
        bench.run(1.6, S.ALERT)
        bench.run(2.6, S.VERIFICATION)
        nonces = [a.nonce for a in bench.acks if a.status is AckStatus.NONCE_ISSUED]
        for _ in range(5 if len(nonces) > issued else 0):  # and repeat an unanswered request
            bench.verdict(bench.dms.request(nonces[-1]))
            if bench.ecu.command.active:
                break
        if bench.ecu.command.active:
            break
    assert bench.ecu.command.active and bench.wire.lost >= 5
    bench.run(0.5, S.DECELERATING)
    assert bench.ecu.command.active


def test_keys_trips_and_restarts_on_the_real_firmware(bench, tmp_path):
    # A board without a key is not started, and says what is missing.
    probe = ecu_serial.connect(bench.wire.laptop_path, bench.key)
    for _ in range(200):
        probe.tick()
        time.sleep(STEP_S)
        if probe.problem:
            break
    assert "no bus key" in probe.problem and not probe.ready
    probe.close()  # which frees the port for provisioning

    bench.provision()
    assert ecu_key_check(bench.key).hex().encode() not in bytes(bench.wire.to_laptop_log)
    with pytest.raises(ProvisionError, match="BOOT"):
        bench.provision(OTHER_KEY, boot_wait_s=0.5)  # nobody at the board: the key stays
    bench.sim.hold_boot()
    bench.provision(OTHER_KEY)
    bench.sim.hold_boot()
    bench.provision()

    bench.start_car()
    bench.until(lambda: bench.ecu.ready)
    first_trip = bench.ecu.board_status()["ack_trip"]
    bench.run(0.3)
    assert bench.ecu.dms_seen
    recorded = list(bench.sent)

    # Power cycle: the key survives, the ECU comes back on a newer trip, and the statuses
    # recorded before the cut are stale to it. A DMS that starts a new trip is heard again.
    bench.sim.power_off()
    bench.state = None
    bench.sim.power_on()
    bench.until(lambda: bench.ecu.ready and bench.ecu.board_status()["ack_trip"] > first_trip)
    for can_id, frame in recorded:
        bench.tap.send(to_message(can_id, frame))
    bench.run(1.3)
    assert not bench.ecu.dms_seen and bench.ecu.counts["status_stale"] == len(recorded)
    bench.dms = FakeDms(bench.key, trip=next_trip("dms-test"))
    bench.run(0.3, S.MONITORING)
    assert bench.ecu.dms_seen

    # The key itself never came back up the cable.
    assert bench.key not in bytes(bench.wire.to_laptop_log)
    assert encode(b"\x02" + bench.key)[1:-1] not in bytes(bench.wire.to_laptop_log)
