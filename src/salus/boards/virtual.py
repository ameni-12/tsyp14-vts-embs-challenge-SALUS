"""A virtual pulse sensor board: the firmware's serial protocol, run in-process for the demo.

It behaves like firmware/core/sal_sensor_app.c on the far end of the USB cable:

  - HELLO            -> INFO (board kind, provisioned, key check value)
  - STREAM + nonce   -> INFO, then a signed BATCH every few samples:
                        seq 4 | board ms 4 | rate cHz 2 | flags 1 | n 1 | n x (red 3, ir 3) | HMAC 16
                        HMAC-SHA-256(key, "salus-ppg1" | nonce | header and samples)[:16]

The real PulseBoard adapter reads it through the same `read()` / `send()` / `close()` calls as a
SerialPort, so the demo pulse passes every check a real board's pulse passes: signature under
the session nonce, rising sequence numbers, no lag. Only the light reaching the sensor is
synthetic (a synth.Signal of "red" levels on the 0..255 scale, turned into 18-bit counts).
"""

import hashlib
import hmac
import time
from collections.abc import Callable

import numpy as np

from salus.boards.link import Board, Decoder, Msg, encode, sensor_key_check
from salus.sensors.pulse_board import FULL_SCALE
from salus.sensors.synth import Signal

RATE_CHZ = 2500  # SAL_SENSOR_RATE_CHZ: 100 samples/s averaged by 4 in the sensor
BATCH_SAMPLES = 8  # MAX_SAMPLES_PER_POLL in sal_sensor_app.c
RED_GAIN = 0.8  # the red LED returns less light than the infrared one
_LABEL = b"salus-ppg1"
_COUNT_MAX = (1 << 18) - 1


class VirtualSensorBoard:
    """SerialPort stand-in for the pulse sensor board. `signal` must be sampled at 25 Hz and
    start at `signal.t0` on `clock`; before and after it the finger reads as absent (no light)."""

    def __init__(self, key: bytes, signal: Signal, *, clock: Callable[[], float] = time.monotonic,
                 full_scale: float = FULL_SCALE) -> None:
        if not full_scale > 0:
            raise ValueError("full scale must be positive")
        self._key = key
        self._check = sensor_key_check(key)
        self._full_scale = full_scale
        self._ir, self._t0 = self._counts(signal), signal.t0
        self._clock = clock
        self._boot = clock()
        self._decoder = Decoder()
        self._out = bytearray()
        self._nonce: bytes | None = None
        self._seq = 0
        self._next = 0  # index of the next sample to send
        self.closed = False
        self.batches_sent = 0
        self.max_batch = 0

    def _counts(self, signal: Signal) -> np.ndarray:
        if signal.kind != "ppg" or abs(signal.fs - RATE_CHZ / 100) > 1e-9:
            raise ValueError(f"the board streams a ppg signal at {RATE_CHZ / 100:g} Hz")
        counts = np.round(signal.channels["red"] * self._full_scale / 255.0)
        return np.clip(counts, 0, _COUNT_MAX).astype(np.int64)

    def replace_signal(self, signal: Signal) -> None:
        """Change the light from the next unsent sample on; the session, sequence numbers and
        board clock carry on as on a real board whose finger changed."""
        self._ir, self._t0 = self._counts(signal), signal.t0
        self._next = min(self._next, len(self._ir))

    # --- the SerialPort side the adapter uses -----------------------------------------------

    def send(self, packet: bytes) -> bool:
        for message in self._decoder.feed(encode(packet)):
            self._on_message(message)
        return True

    def read(self) -> bytes:
        self._stream()
        data, self._out = bytes(self._out), bytearray()
        return data

    def close(self) -> None:
        self.closed = True

    # --- firmware behaviour -----------------------------------------------------------------

    def _on_message(self, message: bytes) -> None:
        if message[0] == Msg.STREAM and len(message) == 9:
            self._nonce, self._seq = message[1:], 0
            self._next = self._index(self._clock())  # stream from now, like the FIFO drain
        if message[0] in (Msg.HELLO, Msg.STREAM):
            flags = 1 | ((self._nonce is not None) << 1)  # provisioned, running
            self._put(bytes([Msg.INFO, 1, Board.SENSOR, flags]) + self._check + bytes(6)
                      + bytes([0, 0]))

    def _index(self, t: float) -> int:
        return max(0, int(np.floor((t - self._t0) * RATE_CHZ / 100)))

    def _stream(self) -> None:
        if self._nonce is None:
            return
        now = self._clock()
        due = min(self._index(now), len(self._ir))
        while due - self._next >= BATCH_SAMPLES:
            self._batch(self._next, self._next + BATCH_SAMPLES, now)
            self._next += BATCH_SAMPLES

    def _batch(self, lo: int, hi: int, now: float) -> None:
        ir = self._ir[lo:hi]
        samples = b"".join(round(RED_GAIN * v).to_bytes(3, "big") + int(v).to_bytes(3, "big")
                           for v in ir)
        newest_ms = int((self._t0 + hi * 100 / RATE_CHZ - self._boot) * 1000) & 0xFFFFFFFF
        data = (self._seq.to_bytes(4, "big") + newest_ms.to_bytes(4, "big")
                + RATE_CHZ.to_bytes(2, "big") + bytes([0, len(ir)]) + samples)
        mac = hmac.new(self._key, _LABEL + self._nonce + data, hashlib.sha256).digest()[:16]
        self._put(bytes([Msg.BATCH]) + data + mac)
        self._seq += 1
        self.batches_sent += 1
        self.max_batch = max(self.max_batch, len(ir))

    def _put(self, packet: bytes) -> None:
        self._out += encode(packet)
