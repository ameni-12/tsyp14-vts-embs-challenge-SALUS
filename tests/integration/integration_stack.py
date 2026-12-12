"""The real DMS and the real vehicle side on the virtual bus, stepped on one hand-wound clock.

Nothing here is a stand-in: `DmsApp`, the gateway, the ECU, the vehicle model and the mock
emergency centre are the production objects. Only the sensors are scripted (a scenario file).
"""

import httpx

from cabinguard.dms.app import DmsApp
from cabinguard.dms.scenario import load_scenario
from cabinguard.protocol.bus import Segment, open_bus
from cabinguard.protocol.ids import TICK_S, SystemState
from cabinguard.protocol.interfaces import Evidence, HmiEvent
from cabinguard.protocol.keys import PSAP_KEY_NAME, load_or_create_key, state_dir
from cabinguard.sensors import synth
from cabinguard.sensors.adapters import PhoneSignals
from cabinguard.sensors.synth import Signal
from cabinguard.vehicle.gateway import PsapForwarder
from cabinguard.vehicle.node import VehicleSide, build
from cabinguard.vehicle.psap import create_app

STEP_S = 0.01
DMS_EVERY = 10  # the DMS control period is 100 ms
START = 5000.0
WALL = 1_797_000_000.0
POSITION = (36.8065, 10.1815)
PSAP_URL = "http://127.0.0.1:8443"
CRUISE_KMH = 72.0
CRUISE_ACCEL_PCT = 13  # roughly holds 72 km/h in the vehicle model


class Clock:
    def __init__(self) -> None:
        self.steps = 0

    def __call__(self) -> float:
        return round(START + self.steps * STEP_S, 6)


class NullHmi:
    async def publish(self, event: HmiEvent) -> None:
        return None


class Stack:
    def __init__(self, scenario: str | None = None, *, driving: bool = True) -> None:
        self.clock = Clock()
        self.psap = create_app(load_or_create_key(state_dir() / PSAP_KEY_NAME, length=32),
                               wall_clock=self.wall_clock)
        self.side: VehicleSide = self._vehicle()
        self.dms_bus = open_bus(Segment.DMS)
        self.app = self._dms()
        self.chassis_tap = open_bus(Segment.CHASSIS)
        self.chassis_ids: set[int] = set()
        self.scenario = load_scenario(scenario) if scenario else None
        self.scenario_start = self.clock()
        self.extra: list[Evidence] = []
        self.phone: PhoneSignals | None = None  # the real signal processing, when fed
        self._batches: list = []
        self.events: list[tuple[float, HmiEvent]] = []
        self.dms_alive = True
        self.driver_active = driving  # small steering corrections, as an attentive driver makes
        self.min_speed_step = 0.0  # most negative speed change in one 10 ms step, km/h
        self.model.set_speed(CRUISE_KMH)
        self.model.set_pedals(accel_pct=CRUISE_ACCEL_PCT, brake_pct=0)

    def _vehicle(self) -> VehicleSide:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.psap))
        return build(clock=self.clock, forwarder=PsapForwarder(PSAP_URL, client=client,
                                                              retry_s=0.0))

    def _dms(self) -> DmsApp:
        return DmsApp(hmi=NullHmi(), bus=self.dms_bus, clock=self.clock,
                      wall_clock=self.wall_clock, position=POSITION)

    def wall_clock(self) -> float:
        return WALL + self.clock() - START

    @property
    def model(self):
        return self.side.node.model

    @property
    def ecu(self):
        return self.side.node.ecu

    @property
    def state(self) -> SystemState:
        return self.app.machine.state

    @property
    def states(self) -> list[SystemState]:
        return [event.state for _, event in self.events]

    def when(self, state: SystemState) -> float:
        """Seconds since the start at which the DMS first entered `state`."""
        return next(t for t, event in self.events if event.state is state) - START

    def step(self) -> None:
        n = self.clock.steps
        if self.dms_alive and n % DMS_EVERY == 0:
            now = self.clock()
            if self.phone is not None:
                self._deliver_phone(now)
            if n % round(TICK_S / STEP_S) == 0:
                self._feed(now)
                for evidence in self.phone.evaluate(now) if self.phone else []:
                    self.app.store.put(evidence)
            self.events += [(now, event) for event in self.app.step()]
        if self.driver_active and n % 50 == 0:
            self.model.set_steering(2.0 if (n // 50) % 2 else -2.0)
        before = self.model.speed_kmh
        self.side.pump()
        self.min_speed_step = min(self.min_speed_step, self.model.speed_kmh - before)
        while (msg := self.chassis_tap.recv(0)) is not None:
            self.chassis_ids.add(msg.arbitration_id)
        self.clock.steps += 1

    def _feed(self, now: float) -> None:
        scripted = self.scenario.evidence(now - self.scenario_start, now=now) \
            if self.scenario else []
        for item in scripted + self.extra:
            self.app.store.put(Evidence(item.family, item.source, now, item.score, item.sqi,
                                        item.hint))

    def feed_phone(self, *signals: Signal) -> None:
        """Play synthetic phone recordings through the real pulse and motion processing.

        Give each signal t0=stack.clock(): batches are delivered when their last sample is due.
        """
        self.phone = self.phone or PhoneSignals(clock=self.clock)
        for signal in signals:
            self._batches += synth.to_batches(signal)
        self._batches.sort(key=lambda batch: batch.t)

    def _deliver_phone(self, now: float) -> None:
        while self._batches and self._batches[0].t + self._batches[0].n / self._batches[0].fs <= now:
            self.phone.put_samples(self._batches.pop(0))

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds / STEP_S)):
            self.step()

    def run_until(self, state: SystemState, limit_s: float = 60.0) -> None:
        for _ in range(round(limit_s / STEP_S)):
            if self.state is state:
                return
            self.step()
        raise AssertionError(f"never reached {state.name}; saw {[s.name for s in self.states]}")

    def restart_vehicle_side(self) -> None:
        """Power-cycle the gateway, ECU and vehicle model; the DMS keeps running."""
        speed = self.model.speed_kmh
        self.side.close()
        self.side = self._vehicle()
        self.model.set_speed(speed)
        self.model.set_pedals(accel_pct=CRUISE_ACCEL_PCT, brake_pct=0)

    def restart_dms(self) -> None:
        self.app = self._dms()
        self.scenario_start = self.clock()

    async def psap_page(self) -> str:
        await self.side.forwarder.flush()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.psap),
                                     base_url=PSAP_URL) as browser:
            return (await browser.get("/")).text

    async def close(self) -> None:
        await self.side.forwarder.aclose()
        self.side.close()
        self.dms_bus.shutdown()
        self.chassis_tap.shutdown()
