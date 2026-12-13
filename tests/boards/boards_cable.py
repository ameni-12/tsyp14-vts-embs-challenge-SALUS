"""A serial cable for tests: a pseudo-terminal whose far end the test holds.

The kernel moves bytes between the two ends of a pseudo-terminal a moment after the write
returns, so a test that writes and reads at once may find nothing there yet. settle() waits
until everything written at either end can be read at the other, which lets tests step the
two sides in turn without sleeping.

The cable waits on its own references to the real clock: tests give the code under test a
fake clock by patching the `time` module, and the cable must not wait on that one.
"""

import fcntl
import os
import pty
import struct
import termios
from time import monotonic as _monotonic
from time import sleep as _sleep

from salus.boards.link import Decoder, SerialPort, encode


def _waiting(fd: int) -> int:
    return struct.unpack("i", fcntl.ioctl(fd, termios.FIONREAD, bytes(4)))[0]


class _CountingPort(SerialPort):
    cable: "Cable"

    def read(self) -> bytes:
        data = super().read()
        self.cable.near_read += len(data)
        return data

    def send(self, packet: bytes) -> bool:
        before = len(self._backlog)
        accepted = super().send(packet)
        self.cable.to_far += before + accepted * len(encode(packet)) - len(self._backlog)
        return accepted


class Cable:
    """`path` is what the code under test opens; the test reads and writes the other end."""

    def __init__(self) -> None:
        self.far, self._near = pty.openpty()
        attrs = termios.tcgetattr(self._near)
        attrs[0] = attrs[1] = attrs[3] = 0  # raw: no echo, no line discipline
        termios.tcsetattr(self._near, termios.TCSANOW, attrs)
        self.path = os.ttyname(self._near)
        os.set_blocking(self.far, False)
        self.decoder = Decoder()
        self.to_near = self.near_read = self.to_far = self.far_read = 0

    def open(self) -> SerialPort:
        port = _CountingPort.open(self.path)
        port.cable = self
        self.near_read = self.to_near  # opening discards what was waiting
        return port

    def write(self, data: bytes) -> None:
        self.to_near += os.write(self.far, data)

    def send(self, packet: bytes) -> None:
        self.write(encode(packet))

    def settle(self, timeout_s: float = 1.0) -> None:
        deadline = _monotonic() + timeout_s
        while self.far >= 0 and _monotonic() < deadline:
            try:
                if (_waiting(self._near) >= self.to_near - self.near_read
                        and _waiting(self.far) >= self.to_far - self.far_read):
                    return
            except OSError:
                return
            _sleep(0.0002)

    def read(self) -> bytes:
        self.settle()
        try:
            data = os.read(self.far, 65536)
        except BlockingIOError:
            return b""
        self.far_read += len(data)
        return data

    def packets(self) -> list[bytes]:
        return self.decoder.feed(self.read())

    def unplug(self) -> None:
        """Both ends go away, as when the USB cable is pulled."""
        for fd in (self._near, self.far):
            if fd >= 0:
                os.close(fd)
        self._near = self.far = -1

    close = unplug
