"""The pulse sensor board (firmware/sensor: an ESP32 with a MAX30102) as a sensor adapter.

The board sends infrared and red reflectance samples in numbered, timestamped batches, each
signed with HMAC-SHA-256 under a key only the board and the DMS hold. A batch is used only if

  - its signature verifies under the nonce this adapter chose for the session, so a recording
    of an earlier session, however healthy the pulse in it, is refused;
  - its number is higher than the last one used, so nothing is used twice;
  - it arrives no more than half a second later than its board timestamp allows, so a pulse
    held back on the cable and played out later is refused;
  - it is well formed.

Anything else is dropped and counted. With nothing authentic for a second the evidence is
"no signal" (sqi 0), never an alarm. Accepted samples feed the same pulse pipeline as the
phone's fingertip camera; only Evidence leaves this module.

UNVALIDATED on hardware: FULL_SCALE maps the sensor's 18-bit counts onto the 0..255 range the
pipeline's contact and saturation thresholds were written for (a finger reads about 50 000
counts and more at the firmware's LED current). Tune it, or the LED current in the firmware,
on the real module.
"""

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
from collections import Counter
from collections.abc import Callable

from salus.boards.link import (
    SENSOR_KEY_LEN,
    Board,
    Decoder,
    Fault,
    Info,
    Msg,
    PortError,
    SerialPort,
    sensor_key_check,
)
from salus.protocol.interfaces import Evidence, EvidenceSink, SampleBatch, SampleSink
from salus.sensors.adapters import EVIDENCE_PERIOD_S, report_pulse
from salus.sensors.ppg import MIN_FS_HZ, PpgProcessor
from salus.sensors.readings import Readings

log = logging.getLogger(__name__)

SOURCE = "board_ppg"
FULL_SCALE = 131072.0  # counts shown to the pipeline as 255. UNVALIDATED
CHANNELS = ("red", "ir")  # the order of the two values in a sample
POLL_S = 0.02
HELLO_PERIOD_S = 0.5
SESSION_TIMEOUT_S = 1.0  # nothing authentic for this long: open a new session
REOPEN_S = 1.0
MAX_LAG_S = 0.5
CLOCK_DRIFT = 0.0005  # the board's clock may run this much slower than the laptop's
MAX_FS_HZ = 400.0
NONCE_LEN = 8
_LABEL = b"salus-ppg1"
_HEADER, _MAC, _SAMPLE, _MAX_SAMPLES = 12, 16, 6, 16


class PulseBoard:
    """SensorAdapter for the pulse sensor board on a serial port."""

    name = "pulse_board"

    def __init__(self, open_port: Callable[[], SerialPort], key: bytes, *,
                 full_scale: float = FULL_SCALE, channel: str = "ir",
                 period_s: float = EVIDENCE_PERIOD_S, poll_s: float = POLL_S,
                 clock: Callable[[], float] = time.monotonic,
                 readings: Readings | None = None, label: str = "board",
                 tap: SampleSink | None = None) -> None:
        if len(key) != SENSOR_KEY_LEN:
            raise ValueError(f"the sensor key is {SENSOR_KEY_LEN} bytes")
        if not full_scale > 0 or channel not in CHANNELS or not period_s > 0 or not poll_s > 0:
            raise ValueError("full scale, period and poll must be positive; channel red or ir")
        self._open_port = open_port
        # The key is kept only inside these two: a keyed hash state and its check value.
        self._keyed = hmac.new(key, _LABEL, hashlib.sha256)
        self._key_check = sensor_key_check(key)
        self._scale = 255.0 / full_scale
        self._at = CHANNELS.index(channel) * 3
        self.period_s, self.poll_s = period_s, poll_s
        self._clock = clock
        self._readings, self.label = readings, label
        self._tap = tap  # gets every accepted batch (recording for calibration)
        self._ppg = PpgProcessor(SOURCE)
        self._port: SerialPort | None = None
        self._decoder = Decoder()
        self._next_open = self._next_hello = clock()
        self._session: hmac.HMAC | None = None
        self._stream_sent = self._last_good = -float("inf")
        self._last_seq = -1
        self._offset: tuple[float, float] | None = None  # (arrival - board time, when seen)
        self.counts: Counter[str] = Counter()
        self.problem: str | None = None

    @property
    def heart_rate_bpm(self) -> float | None:
        return self._ppg.last_hr_bpm

    def evaluate(self, now: float) -> Evidence:
        pulse = self._ppg.evaluate(now)
        if self._readings is not None:
            report_pulse(self._readings, self.label, self._ppg, pulse)
        return pulse

    async def run(self, sink: EvidenceSink) -> None:
        next_emit = self._clock()
        try:
            while True:
                self.poll()
                now = self._clock()
                if now >= next_emit:
                    next_emit = now + self.period_s
                    sink.put(self.evaluate(now))
                await asyncio.sleep(self.poll_s)
        finally:
            self.close()

    def close(self) -> None:
        if self._port is not None:
            self._port.close()
        self._port = None

    # --- the serial side -----------------------------------------------------------------------

    def poll(self) -> None:
        """Take what has arrived and keep the session alive. Never blocks."""
        now = self._clock()
        try:
            if self._port is None:
                if now < self._next_open:
                    return
                self._next_open = now + REOPEN_S
                self._port = self._open_port()
                self._decoder = Decoder()
                self._next_hello = now
            for packet in self._decoder.feed(self._port.read()):
                if packet[0] == Msg.BATCH:
                    self._on_batch(packet[1:], now)
                elif packet[0] == Msg.INFO:
                    self._on_info(packet[1:], now)
            live = now - self._last_good <= SESSION_TIMEOUT_S
            if not live and now >= self._next_hello:
                self._next_hello = now + HELLO_PERIOD_S
                self._port.send(bytes([Msg.HELLO]))
        except PortError as exc:
            self.close()
            self._next_open = now + REOPEN_S
            self._session = None
            self._set_problem(f"serial port: {exc}")

    def _on_info(self, body: bytes, now: float) -> None:
        try:
            info = Info.parse(body)
        except ValueError as exc:
            return self._set_problem(f"the board's answer cannot be read: {exc}")
        if info.board is not Board.SENSOR:
            return self._set_problem("this is the ECU board, not the pulse sensor board")
        if not info.provisioned:
            return self._set_problem("the sensor board holds no key: provision it with "
                                     "python -m salus.boards provision sensor --port PORT")
        if info.key_check != self._key_check:
            return self._set_problem("the sensor board holds a different key than this laptop: "
                                     "provision it again (hold BOOT when asked)")
        self._set_problem("the board does not find its MAX30102: check the four wires"
                          if info.fault is Fault.SENSOR_MISSING else None)
        if (now - self._last_good > SESSION_TIMEOUT_S
                and now - self._stream_sent >= SESSION_TIMEOUT_S and self._port is not None):
            nonce = secrets.token_bytes(NONCE_LEN)  # fresh per session: old recordings fail
            self._session = self._keyed.copy()
            self._session.update(nonce)
            self._stream_sent, self._last_seq, self._offset = now, -1, None
            self._port.send(bytes([Msg.STREAM]) + nonce)
        return None

    def _on_batch(self, body: bytes, now: float) -> None:
        samples = len(body) - _HEADER - _MAC
        if samples < _SAMPLE or samples % _SAMPLE:
            self.counts["malformed"] += 1
            return
        data, signature = body[:-_MAC], body[-_MAC:]
        if self._session is None:
            self.counts["bad_signature"] += 1
            return
        mac = self._session.copy()
        mac.update(data)
        if not hmac.compare_digest(mac.digest()[:_MAC], signature):
            self.counts["bad_signature"] += 1
            return
        seq, board_ms = int.from_bytes(data[:4], "big"), int.from_bytes(data[4:8], "big")
        fs, flags, n = int.from_bytes(data[8:10], "big") / 100, data[10], data[11]
        if (n != samples // _SAMPLE or n > _MAX_SAMPLES or flags & ~1
                or not MIN_FS_HZ <= fs <= MAX_FS_HZ):
            self.counts["malformed"] += 1
            return
        if seq <= self._last_seq:
            self.counts["replayed"] += 1
            return
        offset = now - board_ms / 1000
        if self._offset is not None:
            # The quickest delivery seen so far, let go slowly so that clock drift is not
            # mistaken for delay.
            floor = self._offset[0] + CLOCK_DRIFT * (now - self._offset[1])
            if offset - floor > MAX_LAG_S:
                self.counts["late"] += 1
                return
            offset = min(offset, floor)
        self._offset = (offset, now)
        if seq != self._last_seq + 1 or flags & 1:
            self.counts["gaps"] += 1
        self._last_seq, self._last_good = seq, now
        self.counts["accepted"] += 1
        values = tuple(
            min(255.0, self._scale * int.from_bytes(data[i:i + 3], "big"))
            for i in range(_HEADER + self._at, len(data), _SAMPLE))
        batch = SampleBatch("ppg", fs, now - n / fs, {"red": values})
        if self._tap is not None:
            self._tap.put_samples(batch)
        self._ppg.push(batch)

    def _set_problem(self, problem: str | None) -> None:
        if problem is not None and problem != self.problem:
            log.warning("pulse sensor board: %s", problem)
        self.problem = problem


def connect(path: str, key: bytes, **options) -> PulseBoard:
    """The adapter for the board on `path`."""
    return PulseBoard(lambda: SerialPort.open(path), key, **options)
