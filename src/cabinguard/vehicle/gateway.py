"""The gateway between the DMS segment and the chassis segment.

It forwards an allow-list of CAN IDs with exact lengths and rate limits, and nothing else. It
holds no keys: it cannot read, forge or check a frame, only decide whether its ID, length and
rate are ones this link is allowed to carry. The sealed emergency report (0x1A1) never reaches
the chassis; the gateway hands it, unread, to the emergency centre over HTTP.
"""

import asyncio
import base64
import logging
import os
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import can
import httpx

from cabinguard.protocol.bus import is_plain_data_frame, to_message
from cabinguard.protocol.ids import PSAP_PATH, SEALED_LEN, CanId

log = logging.getLogger(__name__)

_SECURED_LEN = 20  # the fd20 frame; the gateway knows its size, not its key
RATE_WINDOW_S = 1.0
ECHO_MEMORY_S = 1.0
MAX_FRAMES_PER_PUMP = 256
DEFAULT_PSAP_URL = "http://127.0.0.1:8443"


@dataclass(frozen=True)
class Rule:
    length: int
    max_per_s: int


DMS_TO_CHASSIS = {
    int(CanId.DMS_STATUS): Rule(_SECURED_LEN, 15),
    int(CanId.MRM_REQUEST): Rule(_SECURED_LEN, 12),
}
CHASSIS_TO_DMS = {
    # No limit was specified for this direction; these only stop a babbling chassis node.
    int(CanId.MRM_ACK): Rule(_SECURED_LEN, 40),
    int(CanId.VEH_STATE): Rule(_SECURED_LEN, 30),
}
EMERGENCY = Rule(SEALED_LEN, 2)


class _RateLimiter:
    """At most max_per_s frames per ID in any one-second window."""

    def __init__(self) -> None:
        self._sent: dict[tuple[str, int], deque[float]] = {}

    def allow(self, direction: str, can_id: int, rule: Rule, now: float) -> bool:
        sent = self._sent.setdefault((direction, can_id), deque())
        while sent and now - sent[0] >= RATE_WINDOW_S:
            sent.popleft()
        if len(sent) >= rule.max_per_s:
            return False
        sent.append(now)
        return True


class Gateway:
    def __init__(self, dms_bus: can.BusABC, chassis_bus: can.BusABC, *,
                 report_sink: Callable[[bytes], None],
                 clock: Callable[[], float] = time.monotonic,
                 suppress_echo: bool = False) -> None:
        """suppress_echo: set on backends (UDP multicast) that deliver a node's own frames back
        to it, so that the gateway's own transmissions are not counted as dropped traffic."""
        self._dms_bus = dms_bus
        self._chassis_bus = chassis_bus
        self._report_sink = report_sink
        self._clock = clock
        self._suppress_echo = suppress_echo
        self._limiter = _RateLimiter()
        self._echoes: dict[str, deque[tuple[float, int, bytes]]] = {
            "dms_to_chassis": deque(maxlen=128), "chassis_to_dms": deque(maxlen=128)}
        self.counters: Counter[str] = Counter()

    def snapshot(self) -> dict[str, int]:
        """A copy of the counters: forwarded and dropped frames per direction and reason."""
        return dict(self.counters)

    def pump(self) -> int:
        """Route every frame waiting on either segment. Returns how many were handled."""
        handled = 0
        for bus, route, direction in ((self._dms_bus, self.from_dms, "dms_to_chassis"),
                                      (self._chassis_bus, self.from_chassis, "chassis_to_dms")):
            for _ in range(MAX_FRAMES_PER_PUMP):
                try:
                    msg = bus.recv(0)
                except can.CanError:  # e.g. a datagram the UDP backend cannot parse
                    self._drop(direction, "bus_error")
                    continue
                if msg is None:
                    break
                route(msg)
                handled += 1
        return handled

    def from_dms(self, msg: can.Message) -> None:
        # Frame type first, before anything else looks at the frame: an extended-ID, remote or
        # error frame is never a lookalike of an allowed ID.
        if not is_plain_data_frame(msg):
            self._drop("dms_to_chassis", "frame_type")
        elif self._is_echo("chassis_to_dms", msg):
            pass
        elif msg.arbitration_id == CanId.EMERGENCY_INFO:
            self._emergency(msg)
        else:
            self._route("dms_to_chassis", DMS_TO_CHASSIS, self._chassis_bus, msg)

    def from_chassis(self, msg: can.Message) -> None:
        if not is_plain_data_frame(msg):
            self._drop("chassis_to_dms", "frame_type")
        elif not self._is_echo("dms_to_chassis", msg):
            self._route("chassis_to_dms", CHASSIS_TO_DMS, self._dms_bus, msg)

    # --- internals -----------------------------------------------------------------------------

    def _route(self, direction: str, rules: dict[int, Rule], out_bus: can.BusABC,
               msg: can.Message) -> None:
        rule = rules.get(msg.arbitration_id)
        if rule is None:
            self._drop(direction, "unlisted_id")
            return
        data = bytes(msg.data)
        if len(data) != rule.length:
            self._drop(direction, "length")
            return
        now = self._clock()
        if not self._limiter.allow(direction, msg.arbitration_id, rule, now):
            self._drop(direction, "rate")
            return
        try:
            out_bus.send(to_message(msg.arbitration_id, data))
        except can.CanError:
            self._drop(direction, "send_error")
            return
        if self._suppress_echo:
            self._echoes[direction].append((now, msg.arbitration_id, data))
        self.counters[f"{direction}.forwarded"] += 1

    def _emergency(self, msg: can.Message) -> None:
        """0x1A1: to the emergency centre only. There is no path from here to the chassis bus."""
        blob = bytes(msg.data)
        if len(blob) != EMERGENCY.length:
            self.counters["emergency.dropped.length"] += 1
            return
        if not self._limiter.allow("emergency", msg.arbitration_id, EMERGENCY, self._clock()):
            self.counters["emergency.dropped.rate"] += 1
            return
        self.counters["emergency.accepted"] += 1
        self._report_sink(blob)

    def _drop(self, direction: str, reason: str) -> None:
        self.counters[f"{direction}.dropped.{reason}"] += 1

    def _is_echo(self, sent_direction: str, msg: can.Message) -> bool:
        """Is this a frame the gateway itself just put on the segment it now hears it on?"""
        if not self._suppress_echo:
            return False
        pending = self._echoes[sent_direction]
        now = self._clock()
        while pending and now - pending[0][0] > ECHO_MEMORY_S:
            pending.popleft()
        wanted = (msg.arbitration_id, bytes(msg.data))
        for entry in pending:
            if entry[1:] == wanted:
                pending.remove(entry)
                return True
        return False


# --- emergency centre ----------------------------------------------------------------------------


def psap_endpoint() -> str:
    """Where reports are posted: $CABINGUARD_PSAP_URL (an http or https origin) plus PSAP_PATH."""
    raw = os.environ.get("CABINGUARD_PSAP_URL", DEFAULT_PSAP_URL)
    url = urlsplit(raw)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username or url.password
            or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("CABINGUARD_PSAP_URL must be a plain http(s)://host[:port] origin")
    return f"{url.scheme}://{url.netloc}{PSAP_PATH}"


class PsapForwarder:
    """Posts sealed reports to the emergency centre without blocking the bus.

    submit() is called from the gateway and only queues; run() does the HTTP. A report already
    delivered (the DMS may repeat it) is not posted twice. The blob is opaque here.
    """

    def __init__(self, base_url: str | None = None, *, client: httpx.AsyncClient | None = None,
                 attempts: int = 3, retry_s: float = 1.0) -> None:
        self._endpoint = (base_url.rstrip("/") + PSAP_PATH) if base_url else psap_endpoint()
        # trust_env=False: a proxy named in the environment must not receive the report.
        self._client = client or httpx.AsyncClient(timeout=2.0, trust_env=False)
        self._attempts = attempts
        self._retry_s = retry_s
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=16)
        self._pending: set[bytes] = set()
        self._done: OrderedDict[bytes, None] = OrderedDict()
        self.counters: Counter[str] = Counter()

    def submit(self, blob: bytes) -> None:
        if blob in self._pending or blob in self._done:
            self.counters["emergency.dropped.duplicate"] += 1
            return
        try:
            self._queue.put_nowait(blob)
        except asyncio.QueueFull:
            self.counters["emergency.dropped.queue_full"] += 1
            return
        self._pending.add(blob)

    async def run(self) -> None:
        while True:
            await self._deliver(await self._queue.get())

    async def flush(self) -> None:
        """Deliver what is queued now and return."""
        while not self._queue.empty():
            await self._deliver(self._queue.get_nowait())

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _deliver(self, blob: bytes) -> None:
        outcome = "post_failed"
        try:
            outcome = await self._post(blob)
        finally:
            self._pending.discard(blob)
            self.counters[f"emergency.{outcome}"] += 1
        if outcome != "post_failed":  # delivered or refused: sending it again changes nothing
            self._done[blob] = None
            while len(self._done) > 64:
                self._done.popitem(last=False)

    async def _post(self, blob: bytes) -> str:
        body = {"blob_b64": base64.b64encode(blob).decode("ascii")}
        for attempt in range(self._attempts):
            if attempt:
                await asyncio.sleep(self._retry_s)
            try:
                response = await self._client.post(self._endpoint, json=body)
            except httpx.HTTPError as exc:
                log.warning("emergency centre unreachable: %s", type(exc).__name__)
                continue
            if response.is_success:
                return "posted"
            if 400 <= response.status_code < 500:
                log.warning("emergency centre refused the report: %d", response.status_code)
                return "refused"
            log.warning("emergency centre answered %d", response.status_code)
        return "post_failed"
