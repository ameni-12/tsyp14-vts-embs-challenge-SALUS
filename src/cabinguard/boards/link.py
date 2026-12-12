"""Packets over a board's USB serial line. The Python side of firmware/core/sal_link.h.

A packet is `type (1) | body`. On the wire:

    0x00 | COBS(type | body | CRC-16) | 0x00

COBS leaves no zero byte inside a packet, so after garbage (a boot message, a lost byte) the
reader is back in step at the next zero. The CRC catches line errors only; what must be
authentic is authenticated inside the packets (CMAC-tagged CAN frames, HMAC-signed batches).

The port is opened with the standard library (termios): Linux and macOS, no extra package.
"""

import contextlib
import errno
import fcntl
import hashlib
import hmac
import os
import stat
import termios
from dataclasses import dataclass
from enum import IntEnum

from cabinguard.protocol.secure_frame import aes_cmac, crc16_ccitt

MAX_PACKET = 160  # type + body
_MAX_STUFFED = MAX_PACKET + 2 + 2
_TX_BACKLOG = 4096  # bytes kept for a port that is not taking them; beyond it packets are dropped
SENSOR_KEY_NAME = "sensor.key"  # HMAC-SHA-256 key shared by the DMS and the pulse sensor board
SENSOR_KEY_LEN = 32
KCV_LEN = 3
_KCV_LABEL = b"salus-kcv"
PROTO_VERSION = 1
INFO_LEN = 14


class Msg(IntEnum):
    HELLO = 0x01
    PROVISION = 0x02
    START = 0x03
    CAN_IN = 0x04
    VEHICLE = 0x05
    STREAM = 0x11
    INFO = 0x81
    CAN_OUT = 0x84
    STATE = 0x85
    COUNTS = 0x86
    BATCH = 0x91


class Board(IntEnum):
    ECU = 1
    SENSOR = 2


class Fault(IntEnum):
    NONE = 0
    SELF_TEST = 1
    STORAGE = 2
    SENSOR_MISSING = 3


class Refused(IntEnum):
    NONE = 0
    HOLD_BOOT = 1
    NO_KEY = 2
    OLD_TRIP = 3
    RUNNING = 4
    FAULT = 5
    BAD_LENGTH = 6


class PortError(OSError):
    """The serial port is gone (unplugged) or cannot be used."""


def encode(packet: bytes) -> bytes:
    """Wrap a packet (type + body) for the wire."""
    if not 0 < len(packet) <= MAX_PACKET:
        raise ValueError(f"packet must be 1..{MAX_PACKET} bytes, got {len(packet)}")
    raw = packet + crc16_ccitt(packet).to_bytes(2, "big")
    # Each zero-free run goes out behind its length + 1. A packet is at most 162 bytes, so the
    # 254-byte run that COBS treats specially cannot occur.
    stuffed = b"".join(bytes([len(run) + 1]) + run for run in raw.split(b"\x00"))
    return b"\x00" + stuffed + b"\x00"


def _unstuff(stuffed: bytes) -> bytes | None:
    out = bytearray()
    at = 0
    while at < len(stuffed):
        code = stuffed[at]
        run = stuffed[at + 1:at + code]
        if code == 0 or len(run) != code - 1:
            return None
        out += run
        at += code
        if code != 0xFF and at < len(stuffed):
            out.append(0)
    return bytes(out)


class Decoder:
    """Turns received bytes into whole, CRC-checked packets. Bounded: never buffers more than
    one packet's worth; anything that is not a packet is dropped and counted."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._overflow = False
        self.dropped = 0

    def feed(self, data: bytes) -> list[bytes]:
        packets = []
        for byte in data:
            if byte:
                if len(self._buf) < _MAX_STUFFED:
                    self._buf.append(byte)
                else:
                    self._overflow = True
                continue
            stuffed, overflow = bytes(self._buf), self._overflow
            self._buf.clear()
            self._overflow = False
            if not stuffed:
                continue
            raw = None if overflow else _unstuff(stuffed)
            if (raw is None or len(raw) < 3
                    or int.from_bytes(raw[-2:], "big") != crc16_ccitt(raw[:-2])):
                self.dropped += 1
                continue
            packets.append(raw[:-2])
        return packets


def ecu_key_check(key: bytes) -> bytes:
    """Three bytes that tell whether a board holds this bus key, without revealing it."""
    return aes_cmac(key, _KCV_LABEL)[:KCV_LEN]


def sensor_key_check(key: bytes) -> bytes:
    return hmac.new(key, _KCV_LABEL, hashlib.sha256).digest()[:KCV_LEN]


@dataclass(frozen=True)
class Info:
    """What a board says about itself (never its key)."""

    board: Board
    provisioned: bool
    running: bool
    boot_held: bool
    key_check: bytes
    ack_trip: int
    status_trip: int
    request_trip: int
    fault: Fault
    refused: Refused

    @classmethod
    def parse(cls, body: bytes) -> "Info":
        """Raises ValueError for anything that is not a version-1 INFO body."""
        if len(body) != INFO_LEN:
            raise ValueError(f"INFO body must be {INFO_LEN} bytes, got {len(body)}")
        if body[0] != PROTO_VERSION:
            raise ValueError(f"board speaks protocol version {body[0]}, expected {PROTO_VERSION}")
        if body[2] & ~0x07:
            raise ValueError(f"unknown INFO flags: {body[2]:#04x}")
        return cls(Board(body[1]), bool(body[2] & 1), bool(body[2] & 2), bool(body[2] & 4),
                   bytes(body[3:6]), int.from_bytes(body[6:8], "big"),
                   int.from_bytes(body[8:10], "big"), int.from_bytes(body[10:12], "big"),
                   Fault(body[12]), Refused(body[13]))


class SerialPort:
    """A non-blocking serial port. read() and send() never wait; a port that vanished raises
    PortError once and is closed."""

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd
        os.set_blocking(fd, False)
        self._backlog = bytearray()
        self.tx_dropped = 0

    @classmethod
    def open(cls, path: str, *, baud: int = 115200) -> "SerialPort":
        """Open a serial device raw at 115200 8N1, for this process only."""
        speed = getattr(termios, f"B{baud}", None)
        if speed is None:
            raise ValueError(f"unsupported baud rate: {baud}")
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as exc:
            raise PortError(exc.errno, f"cannot open serial port {path}: {exc.strerror}") from exc
        try:
            if not stat.S_ISCHR(os.fstat(fd).st_mode) or not os.isatty(fd):
                raise PortError(errno.ENOTTY, f"{path} is not a serial port")
            attrs = termios.tcgetattr(fd)
            attrs[0] = attrs[1] = attrs[3] = 0  # no input/output translation, no echo, no signals
            # 8 data bits, receiver on, modem lines ignored; no HUPCL, so closing does not
            # drop DTR and reset the board.
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[4] = attrs[5] = speed
            attrs[6][termios.VMIN] = attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            fcntl.ioctl(fd, termios.TIOCEXCL)
            termios.tcflush(fd, termios.TCIOFLUSH)
        except BaseException:
            os.close(fd)
            raise
        return cls(fd)

    @property
    def closed(self) -> bool:
        return self._fd is None

    def read(self) -> bytes:
        """Whatever has arrived, possibly nothing."""
        if self._fd is None:
            raise PortError(errno.EBADF, "serial port is closed")
        try:
            data = os.read(self._fd, 4096)
        except BlockingIOError:
            return b""
        except OSError as exc:
            self.close()
            raise PortError(exc.errno, f"serial port lost: {exc.strerror}") from exc
        return data

    def send(self, packet: bytes) -> bool:
        """Queue one packet and write what the port will take. False if it had to be dropped."""
        if self._fd is None:
            raise PortError(errno.EBADF, "serial port is closed")
        wire = encode(packet)
        accepted = len(self._backlog) + len(wire) <= _TX_BACKLOG
        if accepted:
            self._backlog += wire
        else:
            self.tx_dropped += 1
        try:
            written = os.write(self._fd, self._backlog)
            del self._backlog[:written]
        except BlockingIOError:
            pass
        except OSError as exc:
            self.close()
            raise PortError(exc.errno, f"serial port lost: {exc.strerror}") from exc
        return accepted

    def close(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            with contextlib.suppress(OSError):
                fcntl.ioctl(fd, termios.TIOCNXCL)  # the claim outlives the descriptor otherwise
            os.close(fd)
