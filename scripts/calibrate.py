"""Check the UNVALIDATED sensor thresholds against your own recordings.

    .venv/bin/python -m salus --record rec/ --sensor-serial /dev/ttyACM0   (drive normally)
    .venv/bin/python scripts/calibrate.py rec/ [--label normal|event] [--json report.json]

See src/salus/sensors/calibration.py for what is measured and how verdicts are given.
The recordings are biometric data: delete them once the thresholds are checked.
"""

import argparse
import json
import sys
from pathlib import Path

from salus.sensors.calibration import analyse, render


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path, help="directory written by --record")
    parser.add_argument("--label", choices=("normal", "event"), default="normal",
                        help="normal driving (false alarms) or an acted-out event (detection)")
    parser.add_argument("--json", type=Path, metavar="FILE", help="also write the report here")
    args = parser.parse_args(argv)
    if not args.directory.is_dir():
        print(f"no such directory: {args.directory}", file=sys.stderr)
        return 2
    reports = analyse(args.directory, args.label)
    print(render(reports))
    if args.json:
        args.json.write_text(json.dumps(reports, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
