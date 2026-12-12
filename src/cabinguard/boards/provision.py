"""Putting a key on a board.

How the keys reach the boards: over the USB cable, from the key file in this laptop's state
directory, in one PROVISION packet. The key is never typed, printed or logged, is in no source
file, header or firmware image, and the board never sends it back: it answers with a three-byte
check value (a MAC of a fixed label under the key), which is all this module shows.

A board that already holds a key replaces it only while its BOOT button is held, so a key is
not swapped by mistake or by a stray packet.

Known limits, stated rather than hidden:
  - the cable carries the key in clear, so provision on a direct cable from the laptop that
    owns the key;
  - a classic ESP32 keeps the key in plain flash (no flash encryption, no secure boot here),
    so whoever holds the board or its USB port can read the key out or load other firmware;
  - for the same reason the BOOT rule is a guard against accidents, not against an attacker
    on the USB port: a DevKit's USB adapter can pull the BOOT line low by itself.
"""

import time
from collections.abc import Callable

from cabinguard.boards.link import (
    SENSOR_KEY_LEN,
    Board,
    Decoder,
    Fault,
    Info,
    Msg,
    Refused,
    SerialPort,
    ecu_key_check,
    sensor_key_check,
)

ECU_KEY_LEN = 16
HELLO_PERIOD_S = 0.3
POLL_S = 0.02
ANSWER_WAIT_S = 5.0  # covers a board still booting after the port was opened
BOOT_WAIT_S = 60.0
_NAMES = {Board.ECU: "ECU board", Board.SENSOR: "sensor board"}


class ProvisionError(RuntimeError):
    """Provisioning did not happen; the message says why and never contains key material."""


def expected_check(board: Board, key: bytes) -> bytes:
    """The check value a board of this kind reports for this key. Checks the key's length."""
    length = ECU_KEY_LEN if board is Board.ECU else SENSOR_KEY_LEN
    if len(key) != length:
        raise ValueError(f"the {_NAMES[board]} takes a {length}-byte key")
    return ecu_key_check(key) if board is Board.ECU else sensor_key_check(key)


def ask(port: SerialPort, *, send: bytes | None = None, wait_s: float = ANSWER_WAIT_S,
        accept: Callable[[Info], bool] = lambda info: True,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep) -> Info | None:
    """Send one packet (HELLO, repeated, unless told otherwise) and return the first INFO that
    `accept` takes, or None after wait_s."""
    decoder = Decoder()
    deadline = clock() + wait_s
    next_hello = clock()
    if send is not None:
        port.send(send)
        next_hello += HELLO_PERIOD_S
    while clock() < deadline:
        if clock() >= next_hello:
            next_hello = clock() + HELLO_PERIOD_S
            port.send(bytes([Msg.HELLO]))
        sleep(POLL_S)
        for packet in decoder.feed(port.read()):
            if packet[0] != Msg.INFO:
                continue
            try:
                info = Info.parse(packet[1:])
            except ValueError as exc:
                raise ProvisionError(f"the board's answer cannot be read: {exc}") from None
            if accept(info):
                return info
    return None


def provision(port: SerialPort, board: Board, key: bytes, *,
              boot_wait_s: float = BOOT_WAIT_S, say: Callable[[str], None] = print,
              clock: Callable[[], float] = time.monotonic,
              sleep: Callable[[float], None] = time.sleep) -> Info:
    """Store `key` on the board behind `port` and confirm it by its check value."""
    check = expected_check(board, key)
    timing = {"clock": clock, "sleep": sleep}
    info = ask(port, **timing)
    if info is None:
        raise ProvisionError("no answer from the board: is the firmware flashed, and is this "
                             "the right port?")
    if info.board is not board:
        raise ProvisionError(f"this is the {_NAMES[info.board]}, not the {_NAMES[board]}")
    if info.fault is Fault.SELF_TEST:
        raise ProvisionError("the board reports a fault (SELF_TEST) and will not take a key")
    if info.provisioned and info.key_check == check:
        say(f"The {_NAMES[board]} already holds this key (check value {check.hex()}).")
        return info
    if info.provisioned and not info.boot_held:
        say(f"The {_NAMES[board]} holds another key. To replace it, hold its BOOT button now "
            f"and keep it held (waiting {boot_wait_s:.0f} s)...")
        info = ask(port, wait_s=boot_wait_s, accept=lambda i: i.boot_held, **timing)
        if info is None:
            raise ProvisionError("the BOOT button was not held: the board keeps its old key")
    # The only place the key leaves this process, and only towards the board.
    info = ask(port, send=bytes([Msg.PROVISION]) + key, **timing)
    if info is None:
        raise ProvisionError("no answer from the board after the key was sent")
    if info.refused is Refused.HOLD_BOOT:
        raise ProvisionError("the BOOT button was released too early: the board keeps its old key")
    if info.refused is not Refused.NONE or info.fault is Fault.STORAGE:
        raise ProvisionError(f"the board refused the key ({info.refused.name}, "
                             f"fault {info.fault.name})")
    if not info.provisioned or info.key_check != check:
        raise ProvisionError("the board answered with a different check value: the key was "
                             "not stored as sent")
    say(f"The {_NAMES[board]} now holds the key (check value {check.hex()}).")
    return info
