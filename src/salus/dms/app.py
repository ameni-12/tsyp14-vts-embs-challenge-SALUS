"""The DMS process: sensor adapters -> fusion -> state machine -> secured CAN link and HMI.

Integration builds it like this (every part is injected, nothing is opened behind the back):

    store = EvidenceStore(time.monotonic)        # also the sink for the phone's "I'm OK"
    app = DmsApp(hmi=phone_hmi, bus=open_bus(Segment.DMS), adapters=[webcam, phone], store=store)
    await app.run()                              # until cancelled

`step()` is one 100 ms control period and touches no asyncio, so tests can drive it by hand.
"""

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

import can

from salus.dms.can_client import CanClient
from salus.dms.event_log import LOG_NAME, EventLog
from salus.dms.fusion import Decision, EvidenceStore
from salus.dms.state_machine import Reason, StateMachine
from salus.dms.vehicle_evidence import VehicleEvidence
from salus.protocol import keys
from salus.protocol.ids import STATUS_PERIOD_S, EventClass, SystemState
from salus.protocol.interfaces import HmiEvent, HmiSink, SensorAdapter
from salus.protocol.messages import DmsStatus, VehState
from salus.protocol.sealed import NOT_MEASURED, EcgRhythm, EmergencyInfo
from salus.sensors.readings import Readings

# ALERT and VERIFICATION are held this much longer than the protocol asks, so that the ECU,
# which samples the 10 Hz status on its own clock, still observes their full durations.
HANDSHAKE_GUARD_S = 0.15
FAULT_NONE = 0
NOT_DISCLOSED = 0  # confidence on the bus; the real value is only in the sealed report
FAULT_SENSORS = 1  # too few healthy sensor families (DEGRADED)

_log = logging.getLogger(__name__)


class DmsApp:
    def __init__(self, *, hmi: HmiSink, bus: can.BusABC,
                 adapters: Iterable[SensorAdapter] = (),
                 store: EvidenceStore | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 guard_s: float = HANDSHAKE_GUARD_S,
                 position: tuple[float, float] = (0.0, 0.0),
                 state_dir: Path | None = None,
                 readings: Readings | None = None) -> None:
        lat, lon = position
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"position out of range: {position}")
        self._hmi = hmi
        self._readings = readings  # copied into the emergency report only, never into the fusion
        self._adapters = tuple(adapters)
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._position = (lat, lon)
        self.store = store if store is not None else EvidenceStore(clock)
        self.machine = StateMachine(clock, guard_s=guard_s)
        state_dir = state_dir or keys.state_dir()
        self.client = CanClient.open(bus, clock, state_dir)
        self.log = EventLog(state_dir / LOG_NAME)
        self.vehicle = VehicleEvidence(clock)
        self.store.put(self.vehicle.evidence())  # takes its slot before any adapter can fill up
        self.decision: Decision = self.store.decide()
        self._at_request: Decision | None = None
        self._outbox: asyncio.Queue[HmiEvent] = asyncio.Queue()

    def step(self) -> list[HmiEvent]:
        """One control period: read the bus, fuse, advance the state machine, send."""
        events: list[HmiEvent] = []
        for message in self.client.poll():
            if isinstance(message, VehState):
                self.vehicle.on_state(message)
            else:
                events += self._after(self.machine.on_ack(message))
        self.store.put(self.vehicle.evidence())
        self.decision = decision = self.store.decide()
        responses = [t for t in (decision.response_t, self.vehicle.last_input_t) if t is not None]
        events += self._after(self.machine.update(
            triggered=decision.triggered, healthy=decision.healthy_count,
            response_t=max(responses, default=None), event_class=decision.event_class,
            lost_sensor=decision.lost_sensor))
        fault = FAULT_SENSORS if self.machine.state is SystemState.DEGRADED else FAULT_NONE
        # Data minimisation: the heartbeat is authenticated but not encrypted, and confidence
        # and per-family health differ between a cardiac event and a seizure. Nothing on the
        # bus needs them (the ECU acts on the state alone), so they are not disclosed.
        self.client.tick(DmsStatus(self.machine.state, NOT_DISCLOSED, frozenset(), fault))
        return events

    async def run(self) -> None:
        """Run the adapters, the control loop and the HMI publisher until cancelled."""
        async with asyncio.TaskGroup() as group:
            for adapter in self._adapters:
                group.create_task(self._supervise(adapter))
            group.create_task(self._publish())
            group.create_task(self._control())

    def _after(self, events: list[HmiEvent]) -> list[HmiEvent]:
        """Side effects of the transitions one state-machine call just made (at most one)."""
        for event in events:
            reasons = [self.machine.reason.value]
            if self.machine.reason is Reason.REJECTED and self.machine.reject_reason is not None:
                reasons.append(self.machine.reject_reason.name)
            self.log.write(t=self._wall_clock(), state=event.state, decision=self.decision,
                           reasons=reasons)
            if event.state is SystemState.MRM_REQUESTED:
                self._at_request = self.decision
            elif event.state is SystemState.STOPPED:
                self.client.send_emergency(self._report(event.first_aid))
        return events

    def _report(self, event_class: EventClass | None) -> EmergencyInfo:
        seen = self._at_request or self.decision
        speed = self.vehicle.speed_kmh or 0.0
        return EmergencyInfo(event_class=event_class or EventClass.C3_UNCERTAIN,
                             confidence_pct=seen.confidence_pct, families=seen.firing,
                             unix_time=int(self._wall_clock()), lat_deg=self._position[0],
                             lon_deg=self._position[1], speed_kmh=min(255, round(speed)),
                             event_id=secrets.randbelow(0x10000), **self._vitals())

    def _vitals(self) -> dict:
        """The live readings at the stop, in the report's units (see protocol/sealed.py)."""
        snap = self._readings.snapshot() if self._readings is not None else {}
        pulse, ecg, breathing = snap.get("pulse", {}), snap.get("ecg", {}), snap.get("breathing", {})
        rhythm = ecg.get("rhythm")

        def byte(value, missing):
            return missing if value is None else int(min(254, max(0, round(value))))

        return {"pulse_bpm": byte(pulse.get("hr_bpm"), 0),
                "pulse_irregular_pct": byte(pulse.get("irregular_pct"), NOT_MEASURED),
                "ecg_bpm": byte(ecg.get("hr_bpm"), 0),
                "ecg_ventricular_pct": byte(ecg.get("ventricular_pct"), NOT_MEASURED),
                "ecg_rhythm": EcgRhythm[rhythm] if rhythm in EcgRhythm.__members__
                else EcgRhythm.NOT_MEASURED,
                "breaths_per_min": byte(breathing.get("rate_bpm"), NOT_MEASURED),
                "vitals_simulated": any(v.get("source") == "simulated" for v in snap.values())}

    async def _control(self) -> None:
        due = self._clock()
        while True:
            for event in self.step():
                self._outbox.put_nowait(event)
            due += STATUS_PERIOD_S
            now = self._clock()
            due = max(due, now)  # after a stall, do not send a burst to catch up
            await self._sleep(due - now)

    async def _publish(self) -> None:
        """The HMI gets its events from a queue so a slow phone can never delay the heartbeat."""
        while True:
            event = await self._outbox.get()
            try:
                await self._hmi.publish(event)
            except Exception:  # noqa: BLE001  whatever the sink does, the DMS must keep running
                _log.exception("HMI sink failed; the event was dropped")

    async def _supervise(self, adapter: SensorAdapter) -> None:
        """A crashed adapter is a lost sensor: its evidence goes stale, the DMS keeps running."""
        try:
            await adapter.run(self.store)
        except Exception:  # noqa: BLE001  any adapter failure is handled as a lost sensor
            _log.exception("sensor adapter %r stopped", getattr(adapter, "name", adapter))
