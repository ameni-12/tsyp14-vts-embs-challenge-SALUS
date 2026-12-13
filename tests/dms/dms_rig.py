"""A DMS and a fake ECU on the virtual bus, stepped together on one hand-wound clock."""

from dms_fake_ecu import FakeEcu

from salus.dms.app import DmsApp
from salus.dms.scenario import Scenario, load_scenario
from salus.protocol.bus import Segment, open_bus
from salus.protocol.ids import STATUS_PERIOD_S, TICK_S, SystemState
from salus.protocol.interfaces import Evidence, HmiEvent

START = 1000.0
WALL = 1_797_000_000.0
POSITION = (36.8065, 10.1815)
_TICKS_PER_EVIDENCE = round(TICK_S / STATUS_PERIOD_S)


class Clock:
    def __init__(self, t: float = START) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class RecordingHmi:
    def __init__(self) -> None:
        self.events: list[HmiEvent] = []

    async def publish(self, event: HmiEvent) -> None:
        self.events.append(event)

    @property
    def states(self) -> list[SystemState]:
        return [event.state for event in self.events]


class Rig:
    def __init__(self, scenario: str | Scenario | None = None, *, ecu_alive: bool = True,
                 stop_after_s: float = 0.5, readings=None) -> None:
        self.clock = Clock()
        self.ecu = FakeEcu(self.clock, stop_after_s=stop_after_s)
        self.ecu_alive = ecu_alive
        self.bus = open_bus(Segment.DMS)
        self.app = DmsApp(hmi=RecordingHmi(), bus=self.bus, clock=self.clock,
                          wall_clock=lambda: WALL, position=POSITION,
                          readings=readings)
        self.scenario = load_scenario(scenario) if isinstance(scenario, str) else scenario
        self.extra: list[Evidence] = []  # re-stamped and fed on every evidence tick
        self.events: list[HmiEvent] = []
        self.ticks = 0

    @property
    def state(self) -> SystemState:
        return self.app.machine.state

    @property
    def states(self) -> list[SystemState]:
        return [event.state for event in self.events]

    def tick(self) -> None:
        if self.ticks % _TICKS_PER_EVIDENCE == 0:
            now = self.clock.t
            scripted = self.scenario.evidence(self.ticks * STATUS_PERIOD_S, now=now) \
                if self.scenario else []
            for item in scripted + self.extra:
                self.app.store.put(Evidence(item.family, item.source, now, item.score,
                                            item.sqi, item.hint))
        self.events += self.app.step()
        if self.ecu_alive:
            self.ecu.step()
        self.ticks += 1
        self.clock.t = round(START + self.ticks * STATUS_PERIOD_S, 6)

    def run(self, seconds: float) -> None:
        for _ in range(round(seconds / STATUS_PERIOD_S)):
            self.tick()

    def run_until(self, state: SystemState, limit_s: float = 60.0) -> None:
        for _ in range(round(limit_s / STATUS_PERIOD_S)):
            if self.state is state:
                return
            self.tick()
        raise AssertionError(f"never reached {state.name}; saw {[s.name for s in self.states]}")

    def close(self) -> None:
        self.bus.shutdown()
        self.ecu.close()
