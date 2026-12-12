"""Sliding window of contiguous samples from SampleBatch objects.

A dropout (time jump), a change of sample rate or a missing channel restarts the window, so
analysis never runs across a hole. Out-of-order or overlapping batches are ignored.
"""

import numpy as np

from cabinguard.protocol.interfaces import SampleBatch

GAP_TOL_S = 0.25  # a jump in batch time larger than this is a dropout


class SampleWindow:
    def __init__(
        self, kind: str, channels: tuple[str, ...], window_s: float, optional: tuple[str, ...] = ()
    ) -> None:
        self.kind = kind
        self.required = channels
        self.optional = optional
        self.window_s = window_s
        self.fs = 0.0
        self.end_t: float | None = None  # time just after the newest sample
        self.data: dict[str, np.ndarray] = {}
        self.last_gap_s = 0.0  # length of the dropout that last restarted the window
        self.restarts = 0

    @property
    def n(self) -> int:
        return len(self.data[self.required[0]]) if self.data else 0

    @property
    def duration_s(self) -> float:
        return self.n / self.fs if self.fs > 0 else 0.0

    def push(self, batch: SampleBatch) -> bool:
        """Append a batch. Returns False if it was ignored."""
        if batch.kind != self.kind or not all(c in batch.channels for c in self.required):
            return False
        names = self.required + tuple(c for c in self.optional if c in batch.channels)
        fs = float(batch.fs)
        if self.end_t is not None and batch.t < self.end_t - GAP_TOL_S:
            return False
        gap = 0.0 if self.end_t is None else batch.t - self.end_t
        restart = (
            self.end_t is None
            or abs(fs - self.fs) > 0.01 * fs
            or gap > GAP_TOL_S
            or set(names) != set(self.data)
        )
        if restart:
            self.restarts += 1
            self.last_gap_s = gap if self.end_t is not None else float("inf")
            if abs(fs - self.fs) > 0.01 * fs:
                self.last_gap_s = float("inf")
            self.fs = fs
            self.data = {c: np.empty(0) for c in names}
        keep = max(1, int(self.window_s * fs))
        for c in names:
            values = np.asarray(batch.channels[c], dtype=float)
            self.data[c] = np.concatenate([self.data[c], values])[-keep:]
        self.end_t = batch.t + batch.n / fs
        return True

    def fresh(self, now: float, stale_s: float) -> bool:
        return self.end_t is not None and now - self.end_t <= stale_s
