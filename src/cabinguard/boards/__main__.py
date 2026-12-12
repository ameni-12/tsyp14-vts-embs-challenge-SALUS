"""python -m cabinguard.boards: put a key on an ESP32 board, or ask a board what it is.

    python -m cabinguard.boards provision ecu --port /dev/ttyUSB0
    python -m cabinguard.boards provision sensor --port /dev/ttyUSB1
    python -m cabinguard.boards info --port /dev/ttyUSB0

The ECU board gets the bus key the DMS and the Python ECU use (can.key); the sensor board gets
its own key (sensor.key, created on first use). Both stay in the state directory with
owner-only permissions; this command reads them and sends them down the cable, nothing else.
"""

import argparse
import sys
import time
from collections.abc import Sequence

from cabinguard.boards.link import SENSOR_KEY_LEN, SENSOR_KEY_NAME, Board, PortError, SerialPort
from cabinguard.boards.provision import ECU_KEY_LEN, ProvisionError, ask, provision
from cabinguard.protocol.keys import CAN_KEY_NAME, load_or_create_key, state_dir

_KEY_FILES = {"ecu": (Board.ECU, CAN_KEY_NAME, ECU_KEY_LEN),
              "sensor": (Board.SENSOR, SENSOR_KEY_NAME, SENSOR_KEY_LEN)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m cabinguard.boards", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("provision", help="store the key on a board")
    put.add_argument("board", choices=sorted(_KEY_FILES))
    info = commands.add_parser("info", help="show what a board reports about itself")
    for command in (put, info):
        command.add_argument("--port", required=True, help="serial port, e.g. /dev/ttyUSB0")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    timing = {"clock": time.monotonic, "sleep": time.sleep}
    try:
        port = SerialPort.open(args.port)
        try:
            if args.command == "provision":
                board, name, length = _KEY_FILES[args.board]
                key = load_or_create_key(state_dir() / name, length=length)
                provision(port, board, key, **timing)
                return 0
            info = ask(port, **timing)
            if info is None:
                raise ProvisionError("no answer from the board")
            print(f"{info.board.name} board: "
                  f"{'key check ' + info.key_check.hex() if info.provisioned else 'no key'}, "
                  f"{'running' if info.running else 'not running'}, fault {info.fault.name}, "
                  f"trips ack {info.ack_trip} / status {info.status_trip} / "
                  f"request {info.request_trip}")
            return 0
        finally:
            port.close()
    except (ProvisionError, PortError, PermissionError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
