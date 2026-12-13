"""Try the assistant with the phone app and no car: `python -m salus.assistant [--port 8444]`.

Serves the phone page (DMS state MONITORING, printing sensor samples instead of using them)
and the assistant on the next port. Press Enter in this terminal to play an alert: the
assistant closes at once, which is what the pitch shows. Press Enter again to go back to
normal driving. Needs TAPRA_API_KEY and GEMINI_API_KEY in the shell.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time

from salus.assistant.wiring import build_assistant
from salus.hmi.__main__ import (
    ACCEPT_CERT_HELP,
    DEFAULT_PORT,
    PrintingSinks,
    make_server,
    origins_for,
)
from salus.hmi.server import PhoneHmi, create_app
from salus.hmi.tls import ensure_certificate, lan_addresses, make_token, pairing_url, print_pairing
from salus.protocol.ids import SystemState
from salus.protocol.interfaces import HmiEvent


async def publish(sinks, event: HmiEvent) -> None:
    for sink in sinks:
        await sink.publish(event)


async def keyboard(sinks) -> None:
    """Enter toggles between normal driving and an alert."""
    loop = asyncio.get_running_loop()
    challenge, alerting = 0, False
    while True:
        await loop.run_in_executor(None, sys.stdin.readline)
        alerting = not alerting
        if alerting:
            challenge += 1
            event = HmiEvent(SystemState.ALERT, challenge_id=challenge)
        else:
            event = HmiEvent(SystemState.MONITORING)
        print(f"-> {event.state.name} (assistant {'closed' if alerting else 'open'})", flush=True)
        await publish(sinks, event)


async def serve(host: str, port: int) -> None:
    clock = time.monotonic
    addresses = lan_addresses()
    cert, key = ensure_certificate(addresses)
    token = make_token()
    printing = PrintingSinks()
    hmi = PhoneHmi()
    gate, assistant = build_assistant(token, clock)
    page = create_app(printing, printing, token, clock, hmi=hmi,
                      allowed_origins=origins_for(addresses, port))
    sinks = (hmi, gate)
    await publish(sinks, HmiEvent(SystemState.MONITORING))
    print_pairing(pairing_url(addresses[0] if addresses else "127.0.0.1", port, token),
                  sys.stdout)
    print(ACCEPT_CERT_HELP, flush=True)
    print(f"assistant on port {port + 1}. Press Enter to play an alert, again to end it.",
          flush=True)
    tasks = [asyncio.create_task(make_server(page, host, port, cert, key).serve()),
             asyncio.create_task(make_server(assistant, host, port + 1, cert, key).serve()),
             asyncio.create_task(keyboard(sinks))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m salus.assistant", description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="phone page port")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(serve(args.host, args.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
