"""python -m cabinguard.attacks <name> [options]: run one attack, print one JSON line.

Exit status: 0 the defence held, 1 it did not, 2 the tool could not run.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from cabinguard.attacks import ATTACKS
from cabinguard.attacks.core import AttackOptions, Frame
from cabinguard.attacks.privacy import Capture
from cabinguard.protocol import keys
from cabinguard.protocol.bus import Segment, backend, open_bus

_TAP_ATTACKS = {"flood", "downgrade", "tamper", "sniff_privacy"}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m cabinguard.attacks", description=__doc__)
    p.add_argument("name", choices=sorted(ATTACKS))
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--count", type=int, default=200)
    p.add_argument("--tries", type=int, default=12)
    p.add_argument("--rate-fps", type=int, default=2000)
    p.add_argument("--duration", type=float, default=1.0)
    p.add_argument("--record-s", type=float, default=5.0)
    p.add_argument("--later-s", type=float, default=5.0)
    p.add_argument("--silence-s", type=float, default=1.0)
    p.add_argument("--runs", type=int, default=8)
    p.add_argument("--settle-s", type=float, default=0.3)
    p.add_argument("--compromised", action="store_true",
                   help="read the CAN key from the state dir and attack as a compromised DMS")
    p.add_argument("--no-tap", action="store_true", help="do not open the chassis segment as a tap")
    p.add_argument("--captures", nargs="*", default=[], metavar="LABEL=FILE[,FILE]",
                   help="sniff_privacy: analyse recorded runs (label cardiac or seizure)")
    p.add_argument("--record-label", choices=["cardiac", "seizure"],
                   help="sniff_privacy: record one run to --out while the operator runs a scenario")
    p.add_argument("--out", type=Path)
    p.add_argument("--seconds", type=float, default=10.0)
    return p


def _load_key() -> bytes:
    path = keys.state_dir() / keys.CAN_KEY_NAME
    if not path.exists():
        raise SystemExit(f"no key at {path}: start the DMS once first (the tool never creates keys)")
    return keys.load_or_create_key(path, length=16)


def _read_run(path: str) -> Capture:
    cap = Capture()
    for line in Path(path).read_text().splitlines():
        raw = json.loads(line)
        (cap.chassis if raw.pop("seg") == "chassis" else cap.dms).append(Frame.from_dict(raw))
    return cap


def _record(dms_bus, tap, label: str, out: Path, seconds: float) -> dict:
    end, n = time.monotonic() + seconds, 0
    with out.open("w") as fh:
        while time.monotonic() < end:
            for seg, bus in (("dms", dms_bus), ("chassis", tap)):
                while bus is not None and (msg := bus.recv(timeout=0.005 if seg == "dms" else 0)):
                    fh.write(json.dumps({"seg": seg, **Frame.of(msg).to_dict()}) + "\n")
                    n += 1
    return {"name": "sniff_privacy", "frames_sent": 0, "held": True,
            "observed": {"recorded_frames": n, "label": label, "file": str(out)},
            "evidence": [f"recorded {n} frames for {seconds}s"]}


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    print(f"bus backend: {backend()} (virtual, local UDP multicast or vcan only)", file=sys.stderr)
    opts = AttackOptions(seed=args.seed, count=args.count, tries=args.tries, rate_fps=args.rate_fps,
                         duration_s=args.duration, record_s=args.record_s, later_s=args.later_s,
                         silence_s=args.silence_s, runs=args.runs, settle_s=args.settle_s)
    if args.compromised:
        opts.compromised, opts.key = True, _load_key()
    dms = open_bus(Segment.DMS)
    tap = open_bus(Segment.CHASSIS) if args.name in _TAP_ATTACKS and not args.no_tap else None
    opts.far_bus = tap
    try:
        if args.record_label:
            if not args.out:
                raise SystemExit("--record-label needs --out")
            print(json.dumps(_record(dms, tap, args.record_label, args.out, args.seconds)))
            return 0
        for spec in args.captures:
            label, _, files = spec.partition("=")
            opts.captures[label] = [_read_run(f) for f in files.split(",") if f]
        result = ATTACKS[args.name](dms, opts)
    except (ValueError, OSError) as exc:
        print(json.dumps({"name": args.name, "error": str(exc)}))
        return 2
    finally:
        dms.shutdown()
        if tap is not None:
            tap.shutdown()
    print(result.to_json())
    return 0 if result.held else 1


if __name__ == "__main__":
    sys.exit(main())
