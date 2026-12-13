"""Opt-in recording of raw sensor samples, for checking thresholds on your own hardware.

`python -m salus --record DIR` writes every accepted sample batch (phone pulse and motion,
pulse board) to DIR/<source>_<kind>.jsonl (phone_ppg, phone_imu, board_ppg), one JSON object
per batch:
    {"kind": "ppg" | "imu", "fs": Hz, "t": DMS seconds of the first sample, "channels": {...}}
`scripts/calibrate.py DIR` then measures the signals against the thresholds (calibration.py).

These files are biometric data (pulse and movement of a named volunteer). The directory is
created owner-only (700) and every file 600; nothing is recorded unless asked; delete the files
once the thresholds are checked, and record people only with their written consent.
"""

import json
import os
import re
import threading
from pathlib import Path
from typing import IO

from salus.protocol.interfaces import SampleBatch, SampleSink

_NAME = re.compile(r"^[a-z0-9_]{1,32}$")


class _Tap:
    def __init__(self, inner: SampleSink, recorder: "Recorder", name: str) -> None:
        self._inner, self._recorder, self._name = inner, recorder, name

    def put_samples(self, batch: SampleBatch) -> None:
        self._recorder.write(self._name, batch)
        self._inner.put_samples(batch)


class Recorder:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        self._files: dict[str, IO[str]] = {}
        self._lock = threading.Lock()

    def wrap(self, sink: SampleSink, name: str) -> SampleSink:
        """A sink that records each batch under `name`, then passes it on unchanged."""
        if not _NAME.match(name):
            raise ValueError("a recording name is 1..32 of a-z, 0-9 and _")
        return _Tap(sink, self, name)

    def write(self, name: str, batch: SampleBatch) -> None:
        line = json.dumps({"kind": batch.kind, "fs": batch.fs, "t": batch.t,
                           "channels": {k: list(v) for k, v in batch.channels.items()}})
        with self._lock:
            key = f"{name}_{batch.kind}"
            out = self._files.get(key)
            if out is None:
                fd = os.open(self.directory / f"{key}.jsonl",
                             os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                os.fchmod(fd, 0o600)
                out = self._files[key] = os.fdopen(fd, "a", encoding="utf-8")
            out.write(line + "\n")
            out.flush()

    def close(self) -> None:
        with self._lock:
            for out in self._files.values():
                out.close()
            self._files.clear()


def load(path: Path) -> list[SampleBatch]:
    """The batches of one recording file, in time order. Malformed lines are skipped."""
    batches = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            doc = json.loads(line)
            batches.append(SampleBatch(doc["kind"], float(doc["fs"]), float(doc["t"]),
                                       {k: tuple(v) for k, v in doc["channels"].items()}))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return sorted(batches, key=lambda b: b.t)
