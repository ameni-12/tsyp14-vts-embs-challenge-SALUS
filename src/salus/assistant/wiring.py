"""Builds the assistant from the environment: keys, HTTP client, gate and app."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI

from salus.assistant.clients import Gemini, Keys, Tapra, http_client
from salus.assistant.policy import Gate
from salus.assistant.server import create_assistant_app
from salus.sensors.readings import Readings


def build_assistant(token: str, clock: Callable[[], float], env: dict | None = None,
                    readings: Readings | None = None,
                    keys: Keys | None = None) -> tuple[Gate, FastAPI]:
    """The gate (add it to the HMI sinks so it follows the DMS state) and the app to serve."""
    keys = keys or Keys.from_env(env)
    client = http_client()
    gate = Gate(clock, readings)
    app = create_assistant_app(gate, token, Tapra(keys.tapra, client),
                               Gemini(keys.gemini, keys.gemini_model, client), clock)
    app.router.on_shutdown.append(client.aclose)
    return gate, app
