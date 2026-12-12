"""End to end on the virtual bus: scripted sensors -> real DMS -> gateway -> real ECU -> vehicle
model -> mock emergency centre."""

import pytest
from integration_stack import CRUISE_KMH, STEP_S, Stack

from cabinguard.dms.scenario import load_scenario
from cabinguard.protocol.bus import Segment, open_bus, to_message
from cabinguard.protocol.ids import (
    ALERT_S,
    DECEL_CAP_DMS2,
    VERIFICATION_S,
    CanId,
    MrmStatus,
    SystemState,
)
from cabinguard.sensors import synth

S = SystemState
WARNING = [S.SUSPECT, S.ALERT, S.VERIFICATION, S.MRM_REQUESTED]


@pytest.fixture
async def stack(request):
    stack = Stack(getattr(request, "param", None))
    yield stack
    await stack.close()


def subsequence(needle, haystack) -> bool:
    it = iter(haystack)
    return all(item in it for item in needle)


@pytest.mark.parametrize(("stack", "event_class"),
                         [("cardiac", "C1_CARDIAC"), ("seizure", "C2_SEIZURE")],
                         indirect=["stack"])
async def test_medical_event_ends_in_a_capped_stop_and_a_sealed_report(stack, event_class):
    stack.run(1.5)
    stack.driver_active = False  # the driver is incapacitated: hands off the controls
    stack.run_until(S.STOPPED, limit_s=40.0)

    assert subsequence([*WARNING, S.DECELERATING, S.STOPPED], stack.states)
    assert stack.model.speed_kmh == 0.0
    assert stack.model.hazards_on and stack.model.doors_unlocked
    assert stack.ecu.mrm_status is MrmStatus.STOPPED
    cap_per_step = DECEL_CAP_DMS2 / 10 * 3.6 * STEP_S
    assert stack.min_speed_step >= -cap_per_step - 1e-6  # never braked harder than the cap
    warned_for = stack.when(S.MRM_REQUESTED) - stack.when(S.ALERT)
    assert ALERT_S + VERIFICATION_S <= warned_for <= ALERT_S + VERIFICATION_S + 0.5
    assert stack.when(S.DECELERATING) - stack.when(S.MRM_REQUESTED) <= 0.2

    stack.run(0.5)  # the three report copies leave one per status period
    page = await stack.psap_page()
    assert page.count(event_class) == 1  # three copies on the bus, one report at the centre
    assert stack.chassis_ids == {CanId.DMS_STATUS, CanId.MRM_REQUEST, CanId.MRM_ACK,
                                 CanId.VEH_STATE}  # the report never touched the chassis


@pytest.mark.parametrize("stack", ["normal"], indirect=True)
async def test_normal_driving_for_two_minutes_never_warns_or_brakes(stack):
    stack.run(120.0)
    assert not set(stack.states) & {S.ALERT, S.VERIFICATION, S.MRM_REQUESTED, S.DECELERATING}
    assert stack.model.speed_kmh > CRUISE_KMH - 10
    assert stack.ecu.mrm_status is MrmStatus.NONE
    assert not stack.ecu.distrusted and stack.ecu.failure_count == 0


@pytest.mark.parametrize("stack", ["false_alarm_recovered"], indirect=True)
async def test_false_alarm_the_driver_answers_is_dropped_without_braking(stack):
    stack.driver_active = False  # both hands off the wheel while reaching down
    stack.run(5.5)
    stack.driver_active = True
    stack.run(35.0)
    assert S.ALERT in stack.states  # the warning did start
    assert not set(stack.states) & {S.MRM_REQUESTED, S.DECELERATING, S.STOPPED}
    assert stack.state is S.MONITORING
    assert stack.min_speed_step > -0.02 and not stack.model.hazards_on
    assert stack.ecu.failure_count == 0


@pytest.mark.parametrize("stack", ["sensor_loss"], indirect=True)
async def test_sensor_loss_degrades_and_can_never_brake(stack):
    stack.run(40.0)
    assert S.DEGRADED in stack.states
    assert not set(stack.states) & {S.MRM_REQUESTED, S.DECELERATING, S.STOPPED}
    assert stack.min_speed_step > -0.02


@pytest.mark.parametrize("stack", ["cardiac"], indirect=True)
async def test_driver_cancel_during_the_stop_hands_control_back(stack):
    stack.driver_active = False
    stack.run_until(S.DECELERATING, limit_s=30.0)
    stack.run(1.0)
    stack.model.press_cancel()
    stack.run(1.0)
    assert stack.ecu.mrm_status in (MrmStatus.CANCELLED, MrmStatus.NONE)
    assert stack.state is S.OVERRIDE
    speed = stack.model.speed_kmh
    assert speed > 5.0
    stack.run(2.0)
    assert stack.model.speed_kmh >= speed - 0.5  # braking has stopped
    assert await stack.psap_page() and "C1_CARDIAC" not in await stack.psap_page()


@pytest.mark.parametrize("stack", ["cardiac"], indirect=True)
async def test_dms_crash_before_the_request_never_brakes(stack):
    stack.driver_active = False
    stack.run_until(S.VERIFICATION, limit_s=30.0)
    stack.dms_alive = False
    stack.run(10.0)
    assert stack.ecu.dms_lost
    assert stack.ecu.mrm_status is MrmStatus.NONE
    assert stack.model.speed_kmh > CRUISE_KMH - 10 and not stack.model.hazards_on


@pytest.mark.parametrize("stack", ["cardiac"], indirect=True)
async def test_dms_crash_after_the_stop_was_accepted_still_ends_at_standstill(stack):
    stack.driver_active = False
    stack.run_until(S.DECELERATING, limit_s=30.0)
    stack.dms_alive = False
    stack.run(15.0)
    assert stack.model.speed_kmh == 0.0 and stack.model.hazards_on


async def test_vehicle_side_restart_is_followed_by_the_dms_taking_a_new_trip(stack):
    """The restarted ECU refuses everything up to the trip it remembers, so the DMS moves on."""
    stack.run(2.0)
    assert stack.ecu.dms_seen
    stack.restart_vehicle_side()
    stack.run(2.0)
    assert stack.ecu.dms_seen and not stack.ecu.dms_lost

    stack.scenario, stack.scenario_start = load_scenario("cardiac"), stack.clock()
    stack.driver_active = False
    stack.run_until(S.STOPPED, limit_s=40.0)
    assert stack.model.speed_kmh == 0.0
    assert stack.ecu.failure_count == 0


async def test_restarted_dms_refuses_ecu_frames_recorded_before_an_ecu_restart(stack):
    tap = open_bus(Segment.DMS)
    stack.run(1.0)
    recorded = [msg for msg in iter(lambda: tap.recv(0), None)
                if msg.arbitration_id == CanId.VEH_STATE]
    assert recorded
    stack.restart_vehicle_side()  # the vehicle side now sends on a newer trip
    stack.run(1.0)

    stack.restart_dms()
    while stack.dms_bus.recv(0) is not None:  # drop what the old DMS left unread
        pass
    for msg in recorded:
        tap.send(to_message(CanId.VEH_STATE, bytes(msg.data)))
    assert stack.app.client.poll() == []  # only the recording was waiting on the bus
    assert stack.app.client.rejected["stale"] == len(recorded)
    tap.shutdown()


# --- synthetic phone signals through the real pulse and wheel-motion processing ---------------

@pytest.mark.parametrize("seed", [0, 1, 2])
async def test_pulse_loss_and_slump_on_the_phone_sensors_stop_the_car(stack, seed):
    t0 = stack.clock()
    stack.feed_phone(synth.ppg_pulse_loss(70.0, loss_at_s=20.0, seed=seed, t0=t0),
                     synth.imu_collapse(70.0, collapse_at_s=21.0, seed=seed, t0=t0))
    stack.run(20.0)
    assert not set(stack.states) & set(WARNING)  # 20 s of ordinary driving first
    stack.driver_active = False
    stack.run_until(S.STOPPED, limit_s=50.0)
    assert stack.model.speed_kmh == 0.0
    stack.run(0.5)
    assert "C1_CARDIAC" in await stack.psap_page()


@pytest.mark.parametrize("seed", [0, 1, 2])
async def test_rhythmic_shaking_on_the_wheel_stops_the_car_as_a_seizure(stack, seed):
    t0 = stack.clock()
    stack.feed_phone(synth.ppg_motion_artifact(70.0, seed=seed, t0=t0),
                     synth.imu_rhythmic(70.0, onset_s=20.0, seed=seed, t0=t0))
    stack.run(20.0)
    stack.driver_active = False
    stack.run_until(S.STOPPED, limit_s=50.0)
    stack.run(0.5)
    assert "C2_SEIZURE" in await stack.psap_page()


@pytest.mark.parametrize("seed", [0, 1, 2])
async def test_two_minutes_of_ordinary_phone_signals_never_warn(stack, seed):
    t0 = stack.clock()
    stack.feed_phone(synth.ppg_normal(120.0, seed=seed, t0=t0),
                     synth.imu_steering(120.0, seed=seed, t0=t0))
    stack.run(120.0)
    assert not set(stack.states) & {S.ALERT, S.VERIFICATION, S.MRM_REQUESTED, S.DECELERATING}
    assert stack.model.speed_kmh > CRUISE_KMH - 10


@pytest.mark.parametrize("stack", ["cardiac", "seizure", "sensor_loss"], indirect=True)
async def test_heartbeat_on_the_bus_discloses_neither_confidence_nor_sensor_health(stack):
    """Those two fields differ between a cardiac event and a seizure, and nothing on the bus
    needs them: the ECU acts on the state alone. They go out as zeros."""
    from cabinguard.protocol.keys import CAN_KEY_NAME, load_or_create_key, state_dir
    from cabinguard.protocol.messages import DmsStatus
    from cabinguard.protocol.secure_frame import Receiver

    tap = open_bus(Segment.DMS)
    stack.driver_active = False
    stack.run(20.0)
    rx = Receiver(load_or_create_key(state_dir() / CAN_KEY_NAME, length=16), CanId.DMS_STATUS)
    seen = [DmsStatus.unpack(rx.open(bytes(msg.data))) for msg in iter(lambda: tap.recv(0), None)
            if msg.arbitration_id == CanId.DMS_STATUS]
    tap.shutdown()
    assert len(seen) > 150
    assert {(status.confidence_pct, status.healthy) for status in seen} == {(0, frozenset())}
