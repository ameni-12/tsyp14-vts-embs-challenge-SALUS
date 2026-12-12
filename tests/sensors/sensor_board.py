"""A scripted pulse sensor board on the far end of a pseudo-terminal.

It signs batches exactly as firmware/core/sal_sensor_app.c does, so the adapter's checks are
tested against the real format; the firmware itself is exercised in tests/firmware.
"""

import hashlib
import hmac
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "boards"))  # the test cable lives there

from boards_cable import Cable

from cabinguard.boards.link import Decoder, Msg, encode, sensor_key_check

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
RATE_CHZ = 2500
BATCH = 5


def sign(key: bytes, nonce: bytes, data: bytes) -> bytes:
    return hmac.new(key, b"salus-ppg1" + nonce + data, hashlib.sha256).digest()[:16]


class FakeSensorBoard:
    def __init__(self, key: bytes = KEY) -> None:
        self.cable = Cable()
        self.decoder = Decoder()
        self.key = key
        self.kind, self.provisioned, self.fault = 2, True, 0
        self.key_check = sensor_key_check(key)
        self.nonce: bytes | None = None
        self.nonces: list[bytes] = []
        self.seq = 0
        self.ms = 5_000_000
        self.samples = 0  # samples produced so far: the phase of the pulse
        self.level = 100_000  # infrared counts with a finger on the sensor
        self.red_gain = 0.8  # the red LED returns less light than the infrared one
        self.pulse = True
        self.bpm = 72.0
        self.silent = False
        self.sent: list[bytes] = []  # every batch packet, for replays

    def pump(self) -> None:
        for packet in self.decoder.feed(self.cable.read()):
            if packet[0] == Msg.STREAM and not self.silent and self.provisioned:
                self.nonce, self.seq = packet[1:], 0
                self.nonces.append(self.nonce)
            if packet[0] in (Msg.STREAM, Msg.HELLO) and not self.silent:
                flags = self.provisioned | ((self.nonce is not None) << 1)
                self.cable.send(bytes([Msg.INFO, 1, self.kind, flags]) + self.key_check
                                + bytes(6) + bytes([self.fault, 0]))

    def reading(self) -> tuple[int, int]:
        """One sample: red, infrared."""
        beat = math.sin(2 * math.pi * self.bpm / 60 * self.samples / (RATE_CHZ / 100))
        self.samples += 1
        dip = 0.01 * (beat + 0.3 * beat * beat) if self.pulse else 0.0
        return int(self.red_gain * self.level * (1 - dip)), int(self.level * (1 - dip))

    def batch(self, *, key: bytes | None = None, nonce: bytes | None = None, flags: int = 0,
              seq: int | None = None, n: int = BATCH) -> bytes:
        """The next batch as a packet. Advances the board's time and numbering."""
        samples = b"".join(v.to_bytes(3, "big") for _ in range(n) for v in self.reading())
        self.ms += round(n * 100_000 / RATE_CHZ)
        data = (self.seq if seq is None else seq).to_bytes(4, "big") + (
            self.ms & 0xFFFFFFFF).to_bytes(4, "big") + RATE_CHZ.to_bytes(2, "big") + bytes(
            [flags, n]) + samples
        if seq is None:
            self.seq += 1
        packet = bytes([Msg.BATCH]) + data + sign(key or self.key, nonce or self.nonce or bytes(8),
                                                  data)
        self.sent.append(packet)
        return packet

    def emit(self, **kwargs) -> None:
        """Send the next batch, if a session is open."""
        if self.nonce is not None and not self.silent:
            self.cable.write(encode(self.batch(**kwargs)))
