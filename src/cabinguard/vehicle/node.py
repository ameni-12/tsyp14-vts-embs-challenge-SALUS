"""Wiring of the vehicle side: the ECU and the vehicle model as one node on the chassis segment,
the gateway between the segments, and the loop that keeps them moving.

Everything here is polled: step() and pump() take what is waiting and return, so tests drive
the whole vehicle side synchronously with a clock of their own, and the real process calls the
same methods every couple of milliseconds.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import can

from cabinguard.protocol.bus import Segment, backend, open_bus, to_message
from cabinguard.protocol.ids import CanId
from cabinguard.protocol.keys import (
    CAN_KEY_NAME,
    load_or_create_key,
    load_rx_trip,
    next_trip,
    save_rx_trip,
    state_dir,
)
from cabinguard.protocol.secure_frame import Receiver, resume_after
from cabinguard.vehicle import ecu_serial as ecu_serial_module
from cabinguard.vehicle import icsim
from cabinguard.vehicle.ecu import AdasEcu
from cabinguard.vehicle.ecu_serial import SerialEcu
from cabinguard.vehicle.gateway import Gateway, PsapForwarder
from cabinguard.vehicle.icsim import IcsimMirror
from cabinguard.vehicle.vehicle_model import VehicleModel, VehStatePublisher

log = logging.getLogger(__name__)

MAX_FRAMES_PER_STEP = 256
MAX_STEP_S = 0.1  # a stalled process must not turn into one huge physics step
LOOP_PERIOD_S = 0.005  # measured: about 8 % of one core on the UDP backend, answers in ~10 ms
_STALE_HINT_AFTER = 20


def persistent_receiver(key: bytes, can_id: int, name: str) -> Receiver:
    """A receiver that remembers the sender's trip on disk: recordings stay stale after a restart."""
    return Receiver(key, can_id, last=resume_after(load_rx_trip(name)),
                    on_new_trip=lambda trip: save_rx_trip(name, trip))


class VehicleNode:
    """The ADAS ECU and the vehicle it brakes, sharing one connection to the chassis segment."""

    def __init__(self, key: bytes, bus: can.BusABC, *, ack_trip: int, state_trip: int,
                 clock: Callable[[], float] = time.monotonic,
                 status_rx: Receiver | None = None, request_rx: Receiver | None = None,
                 mirror: IcsimMirror | None = None, ecu: SerialEcu | None = None) -> None:
        self._bus = bus
        self.mirror = mirror
        self._clock = clock
        self.model = VehicleModel()
        if ecu is None:
            self.ecu: AdasEcu | SerialEcu = AdasEcu(
                key, trip=ack_trip, clock=clock, status_rx=status_rx, request_rx=request_rx)
        else:
            # The ECU is the board. Cancel is then the board's button and only that: the model
            # shows what the board reports and can no longer be pressed from this process.
            self.ecu = ecu
            self.model.cancel_source = lambda: ecu.cancel_pressed
        self._publisher = VehStatePublisher(key, trip=state_trip, clock=clock)
        self._last = clock()
        self.bus_errors = 0
        self._stale_hint_given = False

    def step(self) -> None:
        frames = []
        for _ in range(MAX_FRAMES_PER_STEP):
            try:
                msg = self._bus.recv(0)
            except can.CanError:
                self.bus_errors += 1
                continue
            if msg is None:
                break
            frames += self.ecu.on_message(msg)

        now = self._clock()
        dt = min(now - self._last, MAX_STEP_S)
        self._last = now
        if dt > 0:
            self.model.step(dt, self.ecu.command)
        frames += self.ecu.on_vehicle(
            speed_kmh=self.model.speed_kmh, accel_pct=self.model.accel_pct,
            brake_pct=self.model.brake_pct, steering_deg=self.model.steering_deg,
            cancel=self.model.cancel_pressed)
        frames += self.ecu.tick()
        frames += self._publisher.poll(self.model)
        if self.mirror is not None:
            frames += self.mirror.poll(self.model)
        for can_id, data in frames:
            try:
                self._bus.send(to_message(can_id, data))
            except can.CanError:
                self.bus_errors += 1
        self._hint_if_only_stale()

    def status(self) -> dict[str, Any]:
        status = {
            "mrm_status": self.ecu.mrm_status.name,
            "distrusted": self.ecu.distrusted,
            "dms_lost": self.ecu.dms_lost,
            "failure_count": self.ecu.failure_count,
            "counts": dict(self.ecu.counts),
            "bus_errors": self.bus_errors,
        }
        if isinstance(self.ecu, SerialEcu):
            status["board"] = self.ecu.board_status()
        return status

    def _hint_if_only_stale(self) -> None:
        counts = self.ecu.counts
        if (not self._stale_hint_given and not self.ecu.dms_seen
                and counts["status_stale"] >= _STALE_HINT_AFTER):
            self._stale_hint_given = True
            log.warning("every DMS status so far is older than the trip this ECU remembers: "
                        "restart the DMS so that it starts a new trip")


@dataclass
class VehicleSide:
    node: VehicleNode
    gateway: Gateway
    forwarder: PsapForwarder
    buses: list[can.BusABC] = field(default_factory=list)

    def pump(self) -> None:
        self.gateway.pump()  # DMS frames onto the chassis
        self.node.step()  # the ECU reads them and answers
        self.gateway.pump()  # answers and vehicle state back to the DMS

    def status(self) -> dict[str, Any]:
        return {"ecu": self.node.status(),
                "gateway": {**self.gateway.snapshot(), **self.forwarder.counters}}

    def close(self) -> None:
        if isinstance(self.node.ecu, SerialEcu):
            self.node.ecu.close()
        for bus in self.buses:
            bus.shutdown()
        self.buses.clear()


def build(*, clock: Callable[[], float] = time.monotonic,
          forwarder: PsapForwarder | None = None, ecu_serial: str | None = None) -> VehicleSide:
    """Open the buses on the configured backend and wire up the vehicle side.

    ecu_serial: the serial port of the ECU board. Given, the board is the ECU and the Python
    one is not built; the vehicle model and the gateway stay in this process either way.
    """
    key = load_or_create_key(state_dir() / CAN_KEY_NAME, length=16)
    forwarder = forwarder or PsapForwarder()
    ecu_bus, gw_dms, gw_chassis = (open_bus(Segment.CHASSIS), open_bus(Segment.DMS),
                                   open_bus(Segment.CHASSIS))
    mirror = IcsimMirror(clock=clock) if icsim.enabled() else None
    if ecu_serial is None:
        node = VehicleNode(
            key, ecu_bus, ack_trip=next_trip("ecu-ack"), state_trip=next_trip("vehicle-state"),
            clock=clock,
            status_rx=persistent_receiver(key, CanId.DMS_STATUS, "ecu-status"),
            request_rx=persistent_receiver(key, CanId.MRM_REQUEST, "ecu-request"),
            mirror=mirror)
    else:  # the board takes its ack trip when it starts; the laptop counter is the same one
        node = VehicleNode(key, ecu_bus, ack_trip=0, state_trip=next_trip("vehicle-state"),
                           clock=clock, mirror=mirror,
                           ecu=ecu_serial_module.connect(ecu_serial, key, clock=clock))
    # Only the gateway object gets no key: it is built from buses and a sink, nothing else.
    gateway = Gateway(gw_dms, gw_chassis, report_sink=forwarder.submit, clock=clock,
                      suppress_echo=backend() == "udp")
    return VehicleSide(node, gateway, forwarder, [ecu_bus, gw_dms, gw_chassis])


async def run(side: VehicleSide, *, period_s: float = LOOP_PERIOD_S,
              stop: asyncio.Event | None = None) -> None:
    while stop is None or not stop.is_set():
        side.pump()
        await asyncio.sleep(period_s)
