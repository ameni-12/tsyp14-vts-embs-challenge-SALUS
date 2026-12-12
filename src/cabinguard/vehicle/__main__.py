"""python -m cabinguard.vehicle: the gateway, the ADAS ECU and the vehicle model in one process.

The driver's controls are served on 127.0.0.1 (port $CABINGUARD_CONTROL_PORT, default 8442).
The emergency centre is a separate process: python -m cabinguard.vehicle.psap

With --ecu-serial PORT the ECU is the ESP32 board on that port (firmware/ecu) instead of the
Python one; the vehicle model and the gateway stay here.
"""

import argparse
import asyncio
import contextlib
import logging
from collections.abc import Sequence

from cabinguard.protocol.bus import backend
from cabinguard.vehicle.node import build, run
from cabinguard.vehicle.vehicle_model import CONTROL_HOST, control_app, control_port, control_server

log = logging.getLogger("cabinguard.vehicle")


async def _serve(ecu_serial: str | None) -> None:
    side = build(ecu_serial=ecu_serial)
    port = control_port()
    server = control_server(control_app(side.node.model, status=side.status), port=port)

    def stop_on_failure(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            log.error("vehicle side stopped: %r", task.exception())
            server.should_exit = True

    tasks = [asyncio.create_task(run(side)), asyncio.create_task(side.forwarder.run())]
    for task in tasks:
        task.add_done_callback(stop_on_failure)
    log.info("vehicle side up on the %s bus, ECU %s; driver controls at http://%s:%d",
             backend(), f"on the board at {ecu_serial}" if ecu_serial else "in this process",
             CONTROL_HOST, port)
    try:
        await server.serve()  # returns on Ctrl-C
    finally:
        for task in tasks:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.gather(*tasks)
        await side.forwarder.aclose()
        side.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m cabinguard.vehicle", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ecu-serial", metavar="PORT",
                        help="serial port of the ECU board, e.g. /dev/ttyUSB0 "
                             "(default: the ECU runs in this process)")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(_serve(args.ecu_serial))


if __name__ == "__main__":
    main()
