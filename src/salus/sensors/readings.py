"""Live sensor readings shared with the console, the assistant and the emergency report.

Sensors write what they measure (heart rate, signal quality, rhythm, eyes, motion, ECG beat
summary); readers get a snapshot. A reading older than STALE_S is dropped, so a lost sensor
disappears instead of showing an old value. Every reading says where it came from: "phone",
"board", "webcam" or "simulated" (the demo), so a simulated value is never shown as real.

These are readings, not decisions: the fusion never reads this module, so nothing written
here can cause, delay or cancel a stop.
"""

import threading
import time
from collections.abc import Callable

STALE_S = 5.0
FIELDS = {
    "pulse": ("hr_bpm", "quality", "irregular_pct"),
    "motion": ("state",),
    "eyes": ("state", "head"),
    "ecg": ("hr_bpm", "beats_30s", "ventricular_pct", "counts", "rhythm"),
    "breathing": ("rate_bpm",),  # seat-belt strain sensor
}


class Readings:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._data: dict[str, tuple[float, str, dict]] = {}

    def update(self, group: str, source: str, **values: object) -> None:
        if group not in FIELDS:
            raise ValueError(f"unknown reading group {group!r}")
        unknown = set(values) - set(FIELDS[group])
        if unknown:
            raise ValueError(f"unknown {group} fields {sorted(unknown)}")
        with self._lock:
            self._data[group] = (self._clock(), source, dict(values))

    def clear(self, group: str) -> None:
        with self._lock:
            self._data.pop(group, None)

    def snapshot(self) -> dict[str, dict]:
        """{group: {"source": ..., field: value}} for every fresh group."""
        now = self._clock()
        with self._lock:
            return {
                group: {"source": source, **values}
                for group, (t, source, values) in self._data.items()
                if now - t <= STALE_S
            }

    def line(self) -> str:
        """One console line, e.g. 'pulse 72 bpm good (simulated) | eyes open | ...'."""
        snap = self.snapshot()
        parts = []
        if p := snap.get("pulse"):
            hr = f"{p['hr_bpm']:.0f} bpm {p.get('quality') or ''}" if p.get("hr_bpm") else "no pulse"
            irr = p.get("irregular_pct")
            rhythm = f", irregular {irr:.0f} %" if irr is not None else ""
            parts.append(f"pulse {hr.strip()}{rhythm} ({p['source']})")
        if e := snap.get("ecg"):
            hr = f"{e['hr_bpm']:.0f} bpm" if e.get("hr_bpm") else "no beats"
            v = e.get("ventricular_pct")
            share = f", ventricular {v:.0f} %" if v is not None else ""
            parts.append(f"ECG {hr}{share} ({e['source']})")
        if b := snap.get("breathing"):
            rate = f"{b['rate_bpm']:.0f} /min" if b.get("rate_bpm") else "no breathing"
            parts.append(f"breathing {rate} ({b['source']})")
        if m := snap.get("motion"):
            parts.append(f"wheel {m['state']} ({m['source']})")
        if y := snap.get("eyes"):
            parts.append(f"eyes {y['state']}, head {y.get('head') or '?'} ({y['source']})")
        return " | ".join(parts) or "no live readings"
