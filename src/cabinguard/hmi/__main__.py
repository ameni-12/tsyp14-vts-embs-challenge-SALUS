"""Run the phone page on its own: `python -m cabinguard.hmi [--port 8444] [--demo]`.

Samples and button presses are printed instead of going to the DMS. With --demo the server
cycles through the alert states so the page can be tried without the rest of the system.
"""

import argparse
import asyncio
import sys
import time
from collections.abc import Iterator

import uvicorn

from cabinguard.hmi.server import MAX_MESSAGE_BYTES, PhoneHmi, create_app
from cabinguard.hmi.tls import (
    ensure_certificate,
    lan_addresses,
    make_token,
    pairing_url,
    print_pairing,
)
from cabinguard.protocol.ids import EventClass, SystemState
from cabinguard.protocol.interfaces import Evidence, HmiEvent, SampleBatch

DEFAULT_PORT = 8444  # 8443 is the mock emergency centre
ACCEPT_CERT_HELP = """\
A phone browser will warn that the certificate is not trusted (this laptop issued it itself).
  Chrome on Android: tap "Advanced", then "Proceed to <address> (unsafe)".
  Firefox on Android: tap "Advanced...", then "Accept the Risk and Continue".
Then allow the camera and motion sensors when asked, and tap the screen once to enable sound.
"""


class PrintingSinks:
    """SampleSink and EvidenceSink that print a one-line summary (numbers only)."""

    def put_samples(self, batch: SampleBatch) -> None:
        means = {k: round(sum(v) / len(v), 2) for k, v in batch.channels.items()}
        print(f"[{batch.t:9.2f}] {batch.kind} fs={batch.fs:g} n={batch.n} mean={means}", flush=True)

    def put(self, evidence: Evidence) -> None:
        print(f"[{evidence.t:9.2f}] evidence {evidence.source} {evidence.hint.value}", flush=True)


def origins_for(addresses: list[str], port: int) -> set[str]:
    hosts = [*addresses, "127.0.0.1", "localhost"]
    return {f"https://{h if ':' not in h else f'[{h}]'}:{port}" for h in hosts}


def demo_events() -> Iterator[HmiEvent]:
    yield HmiEvent(SystemState.MONITORING)
    challenge = 1
    for first_aid in (EventClass.C1_CARDIAC, EventClass.C2_SEIZURE, EventClass.C3_UNCERTAIN):
        yield HmiEvent(SystemState.ALERT, challenge_id=challenge)
        yield HmiEvent(SystemState.VERIFICATION, challenge_id=challenge)
        yield HmiEvent(SystemState.DECELERATING)
        yield HmiEvent(SystemState.STOPPED, first_aid=first_aid)
        yield HmiEvent(SystemState.MONITORING)
        challenge += 1
    yield HmiEvent(SystemState.DEGRADED, lost_sensor="webcam")
    yield HmiEvent(SystemState.MONITORING)


async def run_demo(hmi: PhoneHmi, step_s: float = 6.0) -> None:
    while True:
        for event in demo_events():
            print(f"demo -> {event.state.name}", flush=True)
            await hmi.publish(event)
            await asyncio.sleep(step_s)


def make_server(app, host: str, port: int, cert, key) -> uvicorn.Server:
    """The HTTPS server for the phone page, with the limits the page was tested under."""
    return uvicorn.Server(uvicorn.Config(
        app, host=host, port=port, ssl_certfile=str(cert), ssl_keyfile=str(key),
        access_log=False, log_level="warning", ws_max_size=4 * MAX_MESSAGE_BYTES,
        ws_ping_interval=1.0, ws_ping_timeout=3.0, server_header=False,
    ))


async def serve(host: str, port: int, demo: bool) -> None:
    addresses = lan_addresses()
    cert, key = ensure_certificate(addresses)
    token = make_token()
    sinks = PrintingSinks()
    hmi = PhoneHmi()
    app = create_app(sinks, sinks, token, time.monotonic, hmi=hmi,
                     allowed_origins=origins_for(addresses, port))
    url = pairing_url(addresses[0] if addresses else "127.0.0.1", port, token)
    print_pairing(url, sys.stdout)
    print(ACCEPT_CERT_HELP, flush=True)
    tasks = [asyncio.create_task(make_server(app, host, port, cert, key).serve())]
    if demo:
        tasks.append(asyncio.create_task(run_demo(hmi)))
    try:
        await tasks[0]
    finally:
        for task in tasks[1:]:
            task.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m cabinguard.hmi")
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: all)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--demo", action="store_true", help="cycle through the alert states")
    args = parser.parse_args()
    asyncio.run(serve(args.host, args.port, args.demo))


if __name__ == "__main__":
    main()
