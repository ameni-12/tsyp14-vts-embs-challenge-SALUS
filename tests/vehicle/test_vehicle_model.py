"""The longitudinal vehicle model, its sealed 0x2A0 publisher and the loopback control API."""

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from vehicle_fakes import KEY, FakeClock, FakeDms

from cabinguard.protocol.ids import DECEL_CAP_DMS2, VEH_STATE_PERIOD_S, CanId, VehFlag
from cabinguard.protocol.secure_frame import FRAME_LEN
from cabinguard.vehicle.ecu import StopCommand
from cabinguard.vehicle.vehicle_model import (
    CONTROL_HOST,
    VehicleModel,
    VehStatePublisher,
    control_app,
    control_server,
)

NO_STOP = StopCommand(False, 0.0)
STOP = StopCommand(True, 2.5)
CAP_MS2 = DECEL_CAP_DMS2 / 10


def run(model: VehicleModel, seconds: float, command: StopCommand = NO_STOP, dt: float = 0.01):
    for _ in range(round(seconds / dt)):
        model.step(dt, command)


def flag(model: VehicleModel, which: VehFlag) -> bool:
    return bool(model.state().flags & (1 << which))


# --- driving -----------------------------------------------------------------------------------


def test_accelerator_speeds_the_car_up_and_brake_slows_it_down():
    model = VehicleModel(speed_kmh=50.0)
    model.set_pedals(accel_pct=60, brake_pct=0)
    run(model, 2.0)
    faster = model.speed_kmh
    assert faster > 50.0
    model.set_pedals(accel_pct=0, brake_pct=50)
    run(model, 2.0)
    assert model.speed_kmh < faster


def test_speed_never_goes_below_zero():
    model = VehicleModel(speed_kmh=5.0)
    model.set_pedals(accel_pct=0, brake_pct=100)
    run(model, 5.0)
    assert model.speed_kmh == 0.0


def test_state_mirrors_the_driver_controls():
    model = VehicleModel(speed_kmh=72.5)
    model.set_pedals(accel_pct=15, brake_pct=0)
    model.set_steering(-12.5)
    state = model.state()
    assert (state.speed_kmh, state.steering_deg, state.accel_pct, state.brake_pct, state.flags) == (
        72.5, -12.5, 15, 0, 0)


@pytest.mark.parametrize("call", [
    lambda m: m.set_speed(-1.0),
    lambda m: m.set_speed(400.0),
    lambda m: m.set_speed(float("nan")),
    lambda m: m.set_pedals(accel_pct=101, brake_pct=0),
    lambda m: m.set_pedals(accel_pct=0, brake_pct=-1),
    lambda m: m.set_steering(5000.0),
    lambda m: m.set_steering(float("inf")),
])
def test_out_of_range_inputs_are_refused(call):
    with pytest.raises(ValueError):
        call(VehicleModel())


# --- during a stop -----------------------------------------------------------------------------


def test_stop_decelerates_at_the_commanded_rate_to_standstill():
    model = VehicleModel(speed_kmh=90.0)  # 25 m/s: 10 s at 2.5 m/s^2
    run(model, 9.0, STOP)
    assert model.speed_kmh == pytest.approx(9.0, abs=0.5)
    run(model, 1.5, STOP)
    assert model.speed_kmh == 0.0


def test_accelerator_is_ignored_during_a_stop():
    model = VehicleModel(speed_kmh=60.0)
    model.set_pedals(accel_pct=100, brake_pct=0)
    run(model, 2.0, STOP)
    assert model.speed_kmh == pytest.approx(60.0 - 2.0 * 2.5 * 3.6, abs=0.5)


def test_hazards_are_on_during_a_stop_and_off_otherwise():
    model = VehicleModel(speed_kmh=60.0)
    run(model, 0.1)
    assert not flag(model, VehFlag.HAZARDS_ON)
    run(model, 0.1, STOP)
    assert flag(model, VehFlag.HAZARDS_ON)
    run(model, 0.1)
    assert not flag(model, VehFlag.HAZARDS_ON)


def test_doors_unlock_only_at_standstill():
    model = VehicleModel(speed_kmh=18.0)  # 5 m/s: stopped after 2 s
    run(model, 1.0, STOP)
    assert not flag(model, VehFlag.DOORS_UNLOCKED)
    run(model, 1.5, STOP)
    assert model.speed_kmh == 0.0
    assert flag(model, VehFlag.DOORS_UNLOCKED)


def test_car_is_held_at_standstill_while_the_stop_lasts():
    model = VehicleModel(speed_kmh=0.0)
    model.set_pedals(accel_pct=100, brake_pct=0)
    run(model, 2.0, STOP)
    assert model.speed_kmh == 0.0


def test_doors_lock_again_once_the_driver_drives_off():
    model = VehicleModel(speed_kmh=0.0)
    run(model, 0.1, STOP)
    assert flag(model, VehFlag.DOORS_UNLOCKED)
    model.set_pedals(accel_pct=80, brake_pct=0)
    run(model, 5.0)
    assert model.speed_kmh > 5.0
    assert not flag(model, VehFlag.DOORS_UNLOCKED)


def test_model_caps_the_deceleration_whatever_it_is_commanded():
    model = VehicleModel(speed_kmh=100.0)
    run(model, 1.0, StopCommand(True, 9.0))
    assert model.speed_kmh == pytest.approx(100.0 - CAP_MS2 * 3.6, abs=0.2)


@settings(max_examples=200, deadline=None)
@given(
    speed=st.floats(0.0, 250.0),
    steps=st.lists(
        st.tuples(st.floats(0.001, 0.2), st.floats(0.0, 30.0), st.integers(0, 100),
                  st.integers(0, 100)),
        min_size=1, max_size=40),
)
def test_deceleration_during_a_stop_never_exceeds_the_cap(speed, steps):
    model = VehicleModel(speed_kmh=speed)
    for dt, commanded, accel, brake in steps:
        model.set_pedals(accel_pct=accel, brake_pct=brake)
        before = model.speed_kmh / 3.6
        model.step(dt, StopCommand(True, commanded))
        after = model.speed_kmh / 3.6
        assert after <= before  # never speeds up during a stop
        assert before - after <= CAP_MS2 * dt + 1e-9


# --- cancel button -----------------------------------------------------------------------------


def test_cancel_press_shows_for_a_few_frames_then_releases():
    model = VehicleModel(speed_kmh=30.0)
    assert not model.cancel_pressed
    model.press_cancel()
    run(model, 0.1)
    assert model.cancel_pressed
    assert flag(model, VehFlag.CANCEL_PRESSED)
    run(model, 1.0)
    assert not model.cancel_pressed


# --- sealed 0x2A0 ------------------------------------------------------------------------------


def test_vehicle_state_is_published_sealed_every_50_ms():
    clock, dms = FakeClock(), FakeDms()
    model = VehicleModel(speed_kmh=64.0)
    publisher = VehStatePublisher(KEY, trip=1, clock=clock)
    frames = []
    for _ in range(100):  # one second in 10 ms steps
        frames += publisher.poll(model)
        clock.advance(0.01)
    assert 19 <= len(frames) <= 21
    assert round(1.0 / VEH_STATE_PERIOD_S) == 20
    can_id, data = frames[0]
    assert can_id == CanId.VEH_STATE
    assert len(data) == FRAME_LEN
    assert dms.open_veh(data).speed_kmh == 64.0


def test_published_state_does_not_open_under_another_key():
    from cabinguard.protocol.secure_frame import FrameError

    publisher = VehStatePublisher(KEY, trip=1, clock=FakeClock())
    (_, data), = publisher.poll(VehicleModel())
    with pytest.raises(FrameError):
        FakeDms(bytes(16)).open_veh(data)


# --- control API -------------------------------------------------------------------------------


def http(app, *, peer: str = "127.0.0.1") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(peer, 50000))
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8442")


@pytest.fixture
async def api():
    model = VehicleModel(speed_kmh=10.0)
    async with http(control_app(model)) as client:
        yield model, client


async def test_control_api_scripts_the_driver(api):
    model, client = api
    assert (await client.post("/speed", json={"kmh": 88.0})).status_code == 200
    assert (await client.post("/pedals", json={"accel_pct": 30, "brake_pct": 0})).status_code == 200
    assert (await client.post("/steering", json={"deg": 4.5})).status_code == 200
    assert (model.speed_kmh, model.accel_pct, model.brake_pct, model.steering_deg) == (
        88.0, 30, 0, 4.5)
    body = (await client.get("/state")).json()
    assert body["speed_kmh"] == 88.0
    assert body["accel_pct"] == 30
    assert body["cancel_pressed"] is False


async def test_control_api_presses_cancel(api):
    model, client = api
    assert (await client.post("/cancel")).status_code == 200
    assert model.cancel_pressed


@pytest.mark.parametrize(("path", "body"), [
    ("/speed", {"kmh": -5}),
    ("/speed", {"kmh": 1e9}),
    ("/speed", {"kmh": "fast"}),
    ("/speed", {}),
    ("/speed", {"kmh": 50, "extra": 1}),
    ("/pedals", {"accel_pct": 101, "brake_pct": 0}),
    ("/pedals", {"accel_pct": 10}),
    ("/steering", {"deg": 99999}),
])
async def test_control_api_refuses_invalid_input(api, path, body):
    model, client = api
    assert (await client.post(path, json=body)).status_code == 422
    assert model.speed_kmh == 10.0
    assert model.accel_pct == 0


async def test_control_api_refuses_callers_that_are_not_on_loopback():
    model = VehicleModel()
    async with http(control_app(model), peer="192.168.1.50") as far:
        assert (await far.post("/speed", json={"kmh": 120.0})).status_code == 403
        assert (await far.get("/state")).status_code == 403
    assert model.speed_kmh == 0.0


async def test_control_api_refuses_a_foreign_host_header_or_a_browser_origin(api):
    model, client = api
    rebinding = await client.post("/speed", json={"kmh": 120.0},
                                  headers={"host": "evil.example:8442"})
    assert rebinding.status_code == 403
    cross_site = await client.post("/cancel", headers={"origin": "https://evil.example"})
    assert cross_site.status_code == 403
    assert model.speed_kmh == 10.0
    assert not model.cancel_pressed


async def test_status_endpoint_adds_the_counters_it_is_given():
    app = control_app(VehicleModel(speed_kmh=33.0), status=lambda: {"gateway": {"dropped": 4}})
    async with http(app) as client:
        body = (await client.get("/status")).json()
    assert body["vehicle"]["speed_kmh"] == 33.0
    assert body["gateway"] == {"dropped": 4}


def test_control_server_binds_to_loopback_only():
    server = control_server(control_app(VehicleModel()), port=8442)
    assert CONTROL_HOST == "127.0.0.1"
    assert server.config.host == "127.0.0.1"
    assert server.config.port == 8442
