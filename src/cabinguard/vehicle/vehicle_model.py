"""A simple longitudinal vehicle model, its sealed 0x2A0 publisher and the driver control API.

The model is the plant the ECU acts on: speed, pedals, steering. During a stop it obeys the
ECU's deceleration (capped again here), ignores the accelerator and shows the hazard lights;
at standstill it unlocks the doors. Demos and tests script the driver through a small HTTP API
that listens on 127.0.0.1 only.
"""

import math
import os
import time
from collections.abc import Callable
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from cabinguard.protocol.ids import DECEL_CAP_DMS2, VEH_STATE_PERIOD_S, CanId, VehFlag
from cabinguard.protocol.messages import VehState
from cabinguard.protocol.secure_frame import Sender
from cabinguard.vehicle.ecu import Frame, StopCommand

MAX_SPEED_KMH = 250.0
MAX_STEERING_DEG = 720.0
MAX_ACCEL_MS2 = 3.0  # full accelerator
MAX_BRAKE_MS2 = 8.0  # full brake pedal
DRAG_PER_S = 0.02  # speed-proportional drag: 20 % pedal settles near 108 km/h
CAP_MS2 = DECEL_CAP_DMS2 / 10
CANCEL_HOLD_S = 0.3  # a button press spans several 50 ms frames
AUTO_LOCK_KMH = 5.0

CONTROL_HOST = "127.0.0.1"  # not configurable: the driver's controls never face the network
DEFAULT_CONTROL_PORT = 8442
_LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _finite_in(name: str, value: float, low: float, high: float) -> float:
    if not (isinstance(value, int | float) and math.isfinite(value) and low <= value <= high):
        raise ValueError(f"{name} must be a number in {low}..{high}, got {value!r}")
    return value


class WiredCancel(RuntimeError):
    """The cancel button is a pin on the ECU board; nothing on the laptop may press it."""


class VehicleModel:
    def __init__(self, *, speed_kmh: float = 0.0) -> None:
        self.speed_kmh = 0.0
        self.accel_pct = 0
        self.brake_pct = 0
        self.steering_deg = 0.0
        self.hazards_on = False
        self.doors_unlocked = False
        self._t = 0.0
        self._cancel_until = 0.0
        # With the ECU on its own board this reads the board's button, and press_cancel is off.
        self.cancel_source: Callable[[], bool] | None = None
        self.set_speed(speed_kmh)

    # --- driver inputs -------------------------------------------------------------------------

    def set_speed(self, kmh: float) -> None:
        self.speed_kmh = float(_finite_in("speed", kmh, 0.0, MAX_SPEED_KMH))

    def set_pedals(self, *, accel_pct: int, brake_pct: int) -> None:
        accel = int(_finite_in("accel_pct", accel_pct, 0, 100))
        self.brake_pct = int(_finite_in("brake_pct", brake_pct, 0, 100))
        self.accel_pct = accel

    def set_steering(self, deg: float) -> None:
        self.steering_deg = float(_finite_in("steering", deg, -MAX_STEERING_DEG, MAX_STEERING_DEG))

    def press_cancel(self) -> None:
        if self.cancel_source is not None:
            raise WiredCancel("cancel is the button wired to the ECU board: press it there")
        self._cancel_until = self._t + CANCEL_HOLD_S

    @property
    def cancel_pressed(self) -> bool:
        if self.cancel_source is not None:
            return bool(self.cancel_source())
        return self._t < self._cancel_until

    # --- physics -------------------------------------------------------------------------------

    def step(self, dt: float, command: StopCommand) -> None:
        """Advance the model by dt seconds under the ECU's current brake command."""
        if not (math.isfinite(dt) and dt > 0):
            raise ValueError(f"dt must be positive, got {dt!r}")
        self._t += dt
        speed_ms = self.speed_kmh / 3.6
        if command.active:
            # Pedals are ignored; the cap holds here too, whatever was commanded.
            accel_ms2 = -min(max(command.decel_ms2, 0.0), CAP_MS2)
        else:
            accel_ms2 = (MAX_ACCEL_MS2 * self.accel_pct / 100
                         - MAX_BRAKE_MS2 * self.brake_pct / 100
                         - DRAG_PER_S * speed_ms)
        speed_ms = min(max(speed_ms + accel_ms2 * dt, 0.0), MAX_SPEED_KMH / 3.6)
        self.speed_kmh = speed_ms * 3.6

        self.hazards_on = command.active
        if command.active and self.speed_kmh == 0.0:
            self.doors_unlocked = True
        elif not command.active and self.speed_kmh > AUTO_LOCK_KMH:
            self.doors_unlocked = False

    def state(self) -> VehState:
        flags = (
            (self.cancel_pressed << VehFlag.CANCEL_PRESSED)
            | (self.hazards_on << VehFlag.HAZARDS_ON)
            | (self.doors_unlocked << VehFlag.DOORS_UNLOCKED)
        )
        return VehState(round(self.speed_kmh, 2), round(self.steering_deg, 1), self.accel_pct,
                        self.brake_pct, flags)


class VehStatePublisher:
    """Seals the model's state as 0x2A0 every 50 ms. poll() returns the frame when one is due."""

    def __init__(self, key: bytes, *, trip: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._tx = Sender(key, CanId.VEH_STATE, trip=trip)
        self._clock = clock
        self._next = clock()

    def poll(self, model: VehicleModel) -> list[Frame]:
        now = self._clock()
        if now < self._next - 1e-6:
            return []
        late = now - self._next
        self._next = self._next + VEH_STATE_PERIOD_S if late < VEH_STATE_PERIOD_S else (
            now + VEH_STATE_PERIOD_S)
        return [(int(CanId.VEH_STATE), self._tx.seal(model.state().pack()))]


# --- control API ---------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SpeedIn(_Strict):
    kmh: float = Field(ge=0, le=MAX_SPEED_KMH, allow_inf_nan=False)


class PedalsIn(_Strict):
    accel_pct: int = Field(ge=0, le=100)
    brake_pct: int = Field(ge=0, le=100)


class SteeringIn(_Strict):
    deg: float = Field(ge=-MAX_STEERING_DEG, le=MAX_STEERING_DEG, allow_inf_nan=False)


def control_app(model: VehicleModel,
                status: Callable[[], dict[str, Any]] | None = None) -> FastAPI:
    """The driver's controls over HTTP. `status` adds read-only counters under GET /status."""
    app = FastAPI(title="CabinGuard vehicle control", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.middleware("http")
    async def loopback_only(request: Request, call_next):
        # Defence in depth behind the 127.0.0.1 bind: no remote peer, no DNS-rebound host name,
        # and no browser page from another origin may move the car.
        client = request.client.host if request.client else ""
        if (client not in _LOOPBACK_CLIENTS or request.url.hostname not in _LOOPBACK_HOSTS
                or "origin" in request.headers):
            return Response(status_code=403)
        return await call_next(request)

    def snapshot() -> dict[str, Any]:
        return {
            "speed_kmh": round(model.speed_kmh, 2),
            "accel_pct": model.accel_pct,
            "brake_pct": model.brake_pct,
            "steering_deg": model.steering_deg,
            "cancel_pressed": model.cancel_pressed,
            "hazards_on": model.hazards_on,
            "doors_unlocked": model.doors_unlocked,
        }

    @app.get("/state")
    async def get_state() -> dict[str, Any]:
        return snapshot()

    @app.get("/status")
    async def get_status() -> dict[str, Any]:
        return {"vehicle": snapshot(), **(status() if status else {})}

    @app.post("/speed")
    async def post_speed(body: SpeedIn) -> dict[str, Any]:
        model.set_speed(body.kmh)
        return snapshot()

    @app.post("/pedals")
    async def post_pedals(body: PedalsIn) -> dict[str, Any]:
        model.set_pedals(accel_pct=body.accel_pct, brake_pct=body.brake_pct)
        return snapshot()

    @app.post("/steering")
    async def post_steering(body: SteeringIn) -> dict[str, Any]:
        model.set_steering(body.deg)
        return snapshot()

    @app.post("/cancel")
    async def post_cancel() -> dict[str, Any]:
        try:
            model.press_cancel()
        except WiredCancel as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return snapshot()

    return app


def control_port() -> int:
    port = int(os.environ.get("CABINGUARD_CONTROL_PORT", DEFAULT_CONTROL_PORT))
    if not 1024 <= port <= 65535:
        raise ValueError(f"CABINGUARD_CONTROL_PORT out of range: {port}")
    return port


def control_server(app: FastAPI, *, port: int) -> uvicorn.Server:
    return uvicorn.Server(uvicorn.Config(app, host=CONTROL_HOST, port=port, log_level="warning"))
