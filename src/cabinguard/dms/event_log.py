"""The DMS event log: one JSON line per state transition, kept in the state directory.

    {"t": unix seconds, "state": "ALERT", "score": 0.91,
     "families": {"CARDIAC": {"score": 0.95, "quality": 0.9}, ...}, "reasons": ["persisted"]}

It records that something happened and how sure the DMS was, for tuning and for audit. It
never holds raw samples, evidence hints or the medical event class: that class exists only
inside the sealed report.
"""

import json
import os
from collections.abc import Sequence
from pathlib import Path

from cabinguard.dms.fusion import Decision
from cabinguard.protocol.ids import SystemState

LOG_NAME = "dms-events.jsonl"


class EventLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.failed = 0
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))

    def write(self, *, t: float, state: SystemState, decision: Decision,
              reasons: Sequence[str]) -> None:
        """Append one line. A full or broken disk must not stop the DMS: failures are counted."""
        line = json.dumps({
            "t": round(t, 3),
            "state": state.name,
            "score": decision.score,
            "families": {family.name: {"score": result.score, "quality": result.quality}
                         for family, result in decision.families.items()},
            "reasons": list(reasons),
        })
        try:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            self.failed += 1
