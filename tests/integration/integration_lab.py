"""Lab hooks that let the attack tools drive the real stack instead of the reference rig.

The attacker gets a connection to the DMS segment (the cabin side, where a rogue device would
be plugged in). The hooks give it the strongest position the tools ask for: a genuine DMS that
has completed the warning and holds a live nonce, ground truth from the ECU, and a tap behind
the gateway for measurements. Nothing in the stack is replaced or weakened.
"""

from integration_stack import CRUISE_ACCEL_PCT, CRUISE_KMH, STEP_S, Stack

from cabinguard.attacks.core import AttackOptions
from cabinguard.dms.scenario import load_scenario
from cabinguard.protocol.bus import Segment, open_bus
from cabinguard.protocol.ids import VERIFICATION_S, CanId, MrmStatus, SystemState
from cabinguard.protocol.keys import CAN_KEY_NAME, load_or_create_key, state_dir
from cabinguard.protocol.messages import DmsStatus
from cabinguard.sensors import synth
from cabinguard.vehicle.gateway import DMS_TO_CHASSIS

S = SystemState
EVENT_AT_S = 12.0  # ordinary driving before the event in the sensor-level privacy runs
CAPTURE_S = 25.0


class Lab:
    def __init__(self) -> None:
        self.stack = Stack("normal")
        self.attacker_bus = open_bus(Segment.DMS)
        self.tap = open_bus(Segment.CHASSIS)
        self.held: SystemState | None = None  # genuine DMS frozen in this state, still alive
        self.freeze_after_event = False
        self._step = self.stack.step
        self.stack.step = self._stepper  # type: ignore[method-assign]

    # --- time -----------------------------------------------------------------------------

    def _stepper(self) -> None:
        stack = self.stack
        if self.held is not None and stack.dms_alive and stack.clock.steps % 10 == 0:
            # The genuine DMS keeps its heartbeat in one state and decides nothing.
            stack.app.client.poll()
            stack.app.client.tick(DmsStatus(self.held, 0, frozenset(), 0))
            alive, stack.dms_alive = stack.dms_alive, False
            try:
                self._step()
            finally:
                stack.dms_alive = alive
        elif self.held is not None:
            alive, stack.dms_alive = stack.dms_alive, False
            try:
                self._step()
            finally:
                stack.dms_alive = alive
        else:
            self._step()

    def sleep(self, seconds: float) -> None:
        self.stack.run(max(seconds, STEP_S))

    # --- hooks ----------------------------------------------------------------------------

    def oracle(self) -> dict:
        ecu, counts = self.stack.ecu, self.stack.ecu.counts
        return {"accepted": counts["OK"], "braking": ecu.command.active,
                "distrusted": ecu.distrusted, "dms_lost": ecu.dms_lost,
                "crashed": self.stack.side.node.bus_errors > 0,
                "drops": {"crc": 0, "length": 0,  # the ECU counts both of these as a bad tag
                          "tag": counts["BAD_TAG"] + counts["status_bad_tag"],
                          "stale": counts["STALE"] + counts["status_stale"]}}

    def release(self) -> None:
        """End whatever the last event left behind: driver cancels, car back to cruise."""
        stack = self.stack
        self.held, stack.dms_alive = None, True
        stack.scenario, stack.scenario_start = load_scenario("normal"), stack.clock()
        if stack.ecu.mrm_status is not MrmStatus.NONE:
            stack.model.press_cancel()
            stack.run(3.0)
        stack.model.set_speed(CRUISE_KMH)
        stack.model.set_pedals(accel_pct=CRUISE_ACCEL_PCT, brake_pct=0)
        stack.driver_active = True
        stack.run(12.0)  # past the DMS override hold
        assert stack.state is S.MONITORING, stack.state

    def scenario(self, complete: bool = True) -> None:
        """A genuine cardiac event: to an accepted stop, or held just before the request."""
        stack = self.stack
        self.release()
        stack.scenario, stack.scenario_start = load_scenario("cardiac"), stack.clock()
        stack.driver_active = False
        if complete:
            stack.run_until(S.DECELERATING, limit_s=30.0)
            stack.run(0.3)
            # The genuine stop is then cancelled by the driver, so that anything the ECU does
            # afterwards is the attacker's doing and not the tail of the genuine event.
            self.release()
            if self.freeze_after_event:
                stack.dms_alive = False
        else:
            stack.run_until(S.VERIFICATION, limit_s=30.0)
            stack.run(VERIFICATION_S)  # full warning observed by the ECU, nonce still live
            assert stack.state is S.VERIFICATION
            self.held = S.VERIFICATION

    def suppress(self) -> None:
        self.stack.dms_alive = False

    def resume(self) -> None:
        self.stack.dms_alive = True

    def medical_run(self, label: str, seed: int) -> None:
        """One whole event from synthetic phone signals, on a freshly started stack."""
        self.stack.side.close()
        self.stack.dms_bus.shutdown()
        self.stack.chassis_tap.shutdown()
        self.stack = stack = Stack()
        self._step = stack.step
        stack.step = self._stepper  # type: ignore[method-assign]
        self.held = None
        t0 = stack.clock()
        if label == "cardiac":
            stack.feed_phone(synth.ppg_pulse_loss(60.0, loss_at_s=EVENT_AT_S, seed=seed, t0=t0),
                             synth.imu_collapse(60.0, collapse_at_s=EVENT_AT_S + 1, seed=seed,
                                                t0=t0))
        else:
            stack.feed_phone(synth.ppg_motion_artifact(60.0, seed=seed, t0=t0),
                             synth.imu_rhythmic(60.0, onset_s=EVENT_AT_S, seed=seed, t0=t0))
        stack.run(EVENT_AT_S)
        stack.driver_active = False
        # The capture starts where the event becomes visible on the bus and has a fixed length.
        # How long detection took is not in it: that depends on the class (see the benchmark).
        stack.run_until(S.SUSPECT, limit_s=30.0)
        for bus in (self.attacker_bus, self.tap):
            while bus.recv(0) is not None:
                pass
        stack.run(CAPTURE_S)
        assert stack.state is S.STOPPED, stack.state

    def options(self, **overrides) -> AttackOptions:
        limits = {can_id: float(rule.max_per_s) for can_id, rule in DMS_TO_CHASSIS.items()}
        assert set(limits) == {CanId.DMS_STATUS, CanId.MRM_REQUEST}
        values = {"seed": 5, "sleep": self.sleep, "now": self.stack.clock, "oracle": self.oracle,
                  "far_bus": self.tap, "scenario": self.scenario, "suppress": self.suppress,
                  "resume": self.resume, "settle_s": 0.2, "record_s": 0.3, "limits": limits}
        return AttackOptions(**(values | overrides))

    def compromised(self, **overrides) -> AttackOptions:
        """The attacker has stolen the CAN key (a compromised DMS)."""
        key = load_or_create_key(state_dir() / CAN_KEY_NAME, length=16)
        return self.options(key=key, compromised=True, **overrides)

    async def close(self) -> None:
        await self.stack.close()
        self.attacker_bus.shutdown()
        self.tap.shutdown()
