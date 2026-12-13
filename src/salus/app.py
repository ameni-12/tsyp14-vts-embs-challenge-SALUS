"""`python -m salus`: the whole DMS side in one process.

    sensors (phone pulse + wheel motion, webcam)  ->  fusion  ->  state machine
          ^                                                         |        |
    phone page (HTTPS, paired by QR code)  <-- alerts, first aid ---+        +--> secured CAN link

    python -m salus                     phone and webcam
    python -m salus --no-webcam         phone only
    python -m salus --scenario cardiac  scripted sensors (add --no-phone --no-webcam for
                                             a run with no hardware at all)
    python -m salus --sensor-serial /dev/ttyUSB1
                                             also the pulse sensor board (firmware/sensor)
    python -m salus --demo cardiac      synthetic raw signals through the real sensor pipelines
                                             and models (pulse, wheel, ECG, and a face when
                                             there is no webcam); the story's event starts at
                                             --demo-event-at seconds. Stories: normal, cardiac,
                                             seizure. Readings are labelled "simulated".
    python -m salus --assistant         also the spoken assistant (normal driving only) on
                                             the next port; needs TAPRA_API_KEY and
                                             GEMINI_API_KEY in the shell (see salus.assistant)

The vehicle side and the mock emergency centre are separate processes:
`python -m salus.vehicle` and `python -m salus.vehicle.psap`.

Everything runs on one event loop: the phone page delivers samples and button presses on it,
and the DMS control period runs on it, so no evidence crosses a thread boundary. Only the
blocking camera reads use a worker thread, inside WebcamAdapter.
"""

import argparse
import asyncio
import functools
import logging
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import can
from fastapi import FastAPI

from salus.boards.link import SENSOR_KEY_LEN, SENSOR_KEY_NAME
from salus.dms.__main__ import ConsoleHmi
from salus.dms.__main__ import build_parser as dms_parser
from salus.dms.app import DmsApp
from salus.dms.fusion import EvidenceStore
from salus.dms.scenario import ScriptedAdapter, load_scenario
from salus.hmi.__main__ import ACCEPT_CERT_HELP, DEFAULT_PORT, make_server, origins_for
from salus.hmi.server import PhoneHmi, create_app
from salus.hmi.tls import (
    ensure_certificate,
    lan_addresses,
    make_token,
    pairing_url,
    print_pairing,
)
from salus.protocol.bus import Segment, open_bus
from salus.protocol.ids import Family
from salus.protocol.interfaces import Evidence, EvidenceSink, Hint, HmiEvent, HmiSink
from salus.protocol.keys import load_or_create_key, state_dir
from salus.sensors import pulse_board
from salus.sensors.adapters import PhoneSignals, WebcamAdapter
from salus.sensors.readings import Readings

POSTURE_SOURCE = "webcam-posture"
log = logging.getLogger(__name__)


class PostureSplit:
    """EvidenceSink wrapper for the webcam.

    The webcam reports under RESPONSIVENESS, a family that can cancel an alarm but can never
    help raise one. A head drop is a posture change, so it is also passed on as MOTION
    evidence. When there is no head drop the MOTION copy carries quality 0 ("no signal"):
    it then neither counts as a working motion sensor nor waters down the wheel sensor.
    """

    def __init__(self, sink: EvidenceSink) -> None:
        self._sink = sink

    def put(self, evidence: Evidence) -> None:
        self._sink.put(evidence)
        if evidence.hint is Hint.COLLAPSE:
            posture = Evidence(Family.MOTION, POSTURE_SOURCE, evidence.t, evidence.score,
                               evidence.sqi, Hint.COLLAPSE)
        else:
            posture = Evidence(Family.MOTION, POSTURE_SOURCE, evidence.t, 0.0, 0.0)
        self._sink.put(posture)


class PostureWebcam:
    """The webcam adapter with its head-drop evidence also counted as motion."""

    name = "webcam"

    def __init__(self, inner: WebcamAdapter) -> None:
        self._inner = inner

    async def run(self, sink: EvidenceSink) -> None:
        await self._inner.run(PostureSplit(sink))


class Tee:
    """Send every HMI event to several sinks; one failing sink does not silence the others."""

    def __init__(self, *sinks: HmiSink) -> None:
        self._sinks = sinks

    async def publish(self, event: HmiEvent) -> None:
        for sink in self._sinks:
            try:
                await sink.publish(event)
            except Exception:
                log.exception("HMI sink %r failed", sink)


@dataclass
class System:
    dms: DmsApp
    hmi: HmiSink
    bus: can.BusABC
    adapters: list = field(default_factory=list)
    web_app: FastAPI | None = None
    token: str | None = None
    addresses: list[str] = field(default_factory=list)
    assistant_app: FastAPI | None = None
    readings: Readings | None = None

    def close(self) -> None:
        self.bus.shutdown()


def build_parser() -> argparse.ArgumentParser:
    parser = dms_parser()  # --scenario, --duration, --position
    parser.prog, parser.description = "python -m salus", __doc__
    parser.add_argument("--no-phone", action="store_true", help="do not serve the phone page")
    parser.add_argument("--no-webcam", action="store_true", help="do not open the webcam")
    parser.add_argument("--host", default="0.0.0.0", help="bind address of the phone page")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="port of the phone page")
    parser.add_argument("--face-model", type=Path, metavar="FILE",
                        help="MediaPipe face_landmarker.task file (default: OpenCV detector)")
    parser.add_argument("--sensor-serial", metavar="PORT",
                        help="serial port of the pulse sensor board, e.g. /dev/ttyUSB1 "
                             "(default: no board)")
    parser.add_argument("--sensor-full-scale", type=float, default=pulse_board.FULL_SCALE,
                        metavar="COUNTS", help="sensor counts treated as full brightness "
                                               "(default: %(default).0f)")
    parser.add_argument("--demo", choices=("normal", "cardiac", "seizure"), metavar="STORY",
                        help="feed synthetic signals through the real pipelines "
                             "(normal, cardiac or seizure)")
    parser.add_argument("--demo-event-at", type=float, default=40.0, metavar="SECONDS",
                        help="when the demo story's event starts (default: %(default).0f)")
    parser.add_argument("--assistant", action="store_true",
                        help="serve the spoken assistant on --port + 1 (normal driving only)")
    return parser


def build_system(args: argparse.Namespace) -> System:
    """Wire the parts together. Opens the bus; opens no camera and no network port."""
    if not 0 < args.port < 65536:
        raise SystemExit("--port must be 1..65535")
    if args.face_model is not None and not args.face_model.is_file():
        raise SystemExit(f"--face-model: no such file: {args.face_model}")
    if not args.sensor_full_scale > 0:
        raise SystemExit("--sensor-full-scale must be positive")
    if args.demo and args.scenario:
        raise SystemExit("--demo and --scenario are alternatives: give one")
    clock = time.monotonic
    store = EvidenceStore(clock)
    readings = Readings(clock)
    adapters: list = []
    sinks: list[HmiSink] = [ConsoleHmi()]
    web_app = token = assistant_app = None
    addresses: list[str] = []
    if args.assistant and args.no_phone:
        raise SystemExit("--assistant needs the phone: drop --no-phone")
    if args.assistant and not 0 < args.port + 1 < 65536:
        raise SystemExit("--assistant uses --port + 1, which must be 1..65535")
    if args.scenario:
        scenario = load_scenario(args.scenario)
        adapters.append(ScriptedAdapter(scenario))
        print(f"scenario {scenario.name}: {scenario.description}", flush=True)
    if args.demo:
        from salus.sensors.demo import DemoFeeder  # only when asked for
        from salus.sensors.ecg import BeatModel

        simulated = PhoneSignals(clock=clock, readings=readings, label="simulated")
        adapters += [simulated, DemoFeeder(args.demo, simulated, readings, face=args.no_webcam,
                                           ecg_model=BeatModel.load(),
                                           event_at_s=args.demo_event_at, clock=clock)]
        print(f"demo {args.demo}: synthetic signals, event at {args.demo_event_at:.0f} s",
              flush=True)
    if not args.no_phone:
        phone, phone_hmi, token = PhoneSignals(clock=clock, readings=readings), PhoneHmi(), make_token()
        addresses = lan_addresses()
        # In the demo the phone is the driver's screen only: its own samples would mix with
        # the simulated ones, so they are dropped.
        web_app = create_app(store, _DropSamples() if args.demo else phone, token, clock,
                             hmi=phone_hmi, allowed_origins=origins_for(addresses, args.port))
        if not args.demo:
            adapters.append(phone)
        sinks.append(phone_hmi)
        if args.assistant:
            from salus.assistant.wiring import build_assistant  # only when asked for
            gate, assistant_app = build_assistant(token, clock, readings=readings)
            sinks.append(gate)
    if not args.no_webcam:
        factory = {}
        if args.face_model is not None:
            from salus.sensors.camera import open_monitor  # imports OpenCV only when used
            factory = {"factory": functools.partial(open_monitor, model_path=str(args.face_model))}
        adapters.append(PostureWebcam(WebcamAdapter(clock=clock, **factory)))
    if args.sensor_serial:
        # The board signs its samples; the key stays in the state directory (see boards/).
        sensor_key = load_or_create_key(state_dir() / SENSOR_KEY_NAME, length=SENSOR_KEY_LEN)
        adapters.append(pulse_board.connect(args.sensor_serial, sensor_key, clock=clock,
                                            full_scale=args.sensor_full_scale))
    if not adapters:
        print("nothing to monitor: drop --no-phone or --no-webcam, or give --scenario NAME",
              file=sys.stderr)
        raise SystemExit(2)
    hmi = Tee(*sinks)
    bus = open_bus(Segment.DMS)
    try:
        dms = DmsApp(hmi=hmi, bus=bus, adapters=adapters, store=store, clock=clock,
                     position=args.position, readings=readings)
    except BaseException:
        bus.shutdown()
        raise
    return System(dms, hmi, bus, adapters, web_app, token, addresses, assistant_app, readings)


class _DropSamples:
    """Sample sink that ignores the phone's samples (demo mode)."""

    def put_samples(self, batch) -> None:
        pass


async def _print_readings(readings: Readings, period_s: float = 5.0) -> None:
    while True:
        await asyncio.sleep(period_s)
        print(f"readings: {readings.line()}", flush=True)


async def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    system = build_system(args)
    tasks = [asyncio.create_task(system.dms.run(), name="dms")]
    if args.demo and system.readings is not None:
        tasks.append(asyncio.create_task(_print_readings(system.readings), name="readings"))
    server = None
    servers: list = []
    try:
        if system.web_app is not None:
            cert, key = ensure_certificate(system.addresses)
            server = make_server(system.web_app, args.host, args.port, cert, key)
            host = system.addresses[0] if system.addresses else "127.0.0.1"
            print_pairing(pairing_url(host, args.port, system.token), sys.stdout)
            print(ACCEPT_CERT_HELP, flush=True)
            tasks.append(asyncio.create_task(server.serve(), name="phone-page"))
        if system.assistant_app is not None:
            assistant_server = make_server(system.assistant_app, args.host, args.port + 1,
                                           cert, key)
            servers.append(assistant_server)
            print(f"spoken assistant on port {args.port + 1} (normal driving only)", flush=True)
            tasks.append(asyncio.create_task(assistant_server.serve(), name="assistant"))
        done, _ = await asyncio.wait(tasks, timeout=args.duration,
                                     return_when=asyncio.FIRST_COMPLETED)
        failed = [task for task in done if not task.cancelled() and task.exception()]
        for task in failed:
            log.error("%s stopped: %r", task.get_name(), task.exception())
        return 1 if failed else 0
    finally:
        if server is not None:
            server.should_exit = True
        for extra in servers:
            extra.should_exit = True
        for task in tasks:
            if task.get_name() in ("dms", "readings"):
                task.cancel()
        # Wait for all: the page server needs a moment to close its connections cleanly.
        await asyncio.gather(*tasks, return_exceptions=True)
        system.close()


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        return asyncio.run(run(argv))
    except KeyboardInterrupt:
        return 0
