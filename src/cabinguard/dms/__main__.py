"""`python -m cabinguard.dms`: run the DMS on the DMS bus segment.

    python -m cabinguard.dms --scenario cardiac      replay a scripted event, no sensors needed

The integration step passes real sensor adapters and the phone HMI to `run()` (or builds
`DmsApp` itself); with neither adapters nor a scenario there is nothing to monitor.
"""

import argparse
import asyncio
import logging
import sys
import time
from collections.abc import Iterable, Sequence

from cabinguard.dms.app import DmsApp
from cabinguard.dms.scenario import ScriptedAdapter, load_scenario, scenario_names
from cabinguard.protocol.bus import Segment, open_bus
from cabinguard.protocol.interfaces import HmiEvent, HmiSink, SensorAdapter


class ConsoleHmi:
    """An HmiSink for a terminal: one line per state change."""

    def __init__(self) -> None:
        self._start = time.monotonic()

    async def publish(self, event: HmiEvent) -> None:
        parts = [f"{time.monotonic() - self._start:7.1f}s", event.state.name]
        if event.challenge_id is not None:
            parts.append(f"prompt #{event.challenge_id}: are you OK?")
        if event.lost_sensor is not None:
            parts.append(f"sensor lost: {event.lost_sensor}")
        if event.first_aid is not None:
            parts.append(f"first-aid card: {event.first_aid.name}")
        print("  ".join(parts), flush=True)


def _position(text: str) -> tuple[float, float]:
    try:
        lat, lon = (float(part) for part in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("expected LAT,LON in degrees") from None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise argparse.ArgumentTypeError("latitude must be -90..90 and longitude -180..180")
    return lat, lon


def _duration(text: str) -> float:
    try:
        seconds = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a number of seconds") from None
    if not 0.0 < seconds <= 86_400.0:
        raise argparse.ArgumentTypeError("duration must be over 0 and at most one day")
    return seconds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m cabinguard.dms", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=scenario_names(),
                        help="replay scripted evidence instead of reading sensors")
    parser.add_argument("--duration", type=_duration, metavar="SECONDS",
                        help="stop after this long (default: run until interrupted)")
    parser.add_argument("--position", type=_position, default=(0.0, 0.0), metavar="LAT,LON",
                        help="vehicle position put in the sealed emergency report")
    return parser


async def run(argv: Sequence[str] | None = None, *, hmi: HmiSink | None = None,
              adapters: Iterable[SensorAdapter] = ()) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    adapters = list(adapters)
    if args.scenario:
        scenario = load_scenario(args.scenario)
        adapters.append(ScriptedAdapter(scenario))
        print(f"scenario {scenario.name}: {scenario.description}", flush=True)
    if not adapters:
        parser.error("no sensor adapters: use --scenario NAME, or start the integrated system")
    bus = open_bus(Segment.DMS)
    try:
        app = DmsApp(hmi=hmi or ConsoleHmi(), bus=bus, adapters=adapters, position=args.position)
        try:
            async with asyncio.timeout(args.duration):
                await app.run()
        except TimeoutError:
            pass
    finally:
        bus.shutdown()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        return asyncio.run(run(argv))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
