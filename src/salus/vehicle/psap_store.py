"""In-memory incident board of the mock emergency centre.

One process, one event loop: every change runs without an await between check and write, so two
dispatchers pressing "Acknowledge" at once get one 200 and one 409, never a double transition.
`version` grows on each change; the live stream compares it to know when to push a snapshot.
"""

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from enum import StrEnum

from salus.protocol.ids import EventClass
from salus.protocol.sealed import EmergencyInfo

MAX_REPORTS = 50


class Status(StrEnum):
    NEW = "new"
    ACKNOWLEDGED = "acknowledged"
    DISPATCHED = "dispatched"
    RESOLVED = "resolved"


# Forward only. An open incident may be closed without a unit (false alarm, driver recovered).
NEXT = {
    Status.NEW: {Status.ACKNOWLEDGED, Status.RESOLVED},
    Status.ACKNOWLEDGED: {Status.DISPATCHED, Status.RESOLVED},
    Status.DISPATCHED: {Status.RESOLVED},
    Status.RESOLVED: set(),
}
REPORTED_CLASSES = (EventClass.C1_CARDIAC, EventClass.C2_SEIZURE, EventClass.C3_UNCERTAIN)


@dataclass(frozen=True)
class Action:
    unix: float
    operator: str
    status: Status


@dataclass
class Incident:
    id: int
    received_unix: float
    info: EmergencyInfo
    status: Status = Status.NEW
    log: list[Action] = field(default_factory=list)

    @property
    def acknowledged_unix(self) -> float | None:
        return next((a.unix for a in self.log if a.status is not Status.RESOLVED), None)


class TransitionError(Exception):
    """The incident is not in a state that allows this step (someone else got there first)."""


class RateLimit:
    """At most `per_s` events in any one-second window of the given (monotonic) clock."""

    def __init__(self, per_s: int) -> None:
        self.per_s = per_s
        self._recent: deque[float] = deque()

    def exceeded(self, now: float) -> bool:
        while self._recent and now - self._recent[0] >= 1.0:
            self._recent.popleft()
        if len(self._recent) >= self.per_s:
            return True
        self._recent.append(now)
        return False


class Board:
    def __init__(self, max_reports: int = MAX_REPORTS) -> None:
        self.max_reports = max_reports
        self._by_blob: OrderedDict[bytes, Incident] = OrderedDict()  # a repeat is not a new event
        self._by_id: dict[int, Incident] = {}
        self._next_id = 1
        self.rejected = 0  # bad, forged or replayed posts: counted, never explained
        self.version = 0

    def __len__(self) -> int:
        return len(self._by_blob)

    def __contains__(self, blob: bytes) -> bool:
        return blob in self._by_blob

    def newest_first(self) -> list[Incident]:
        return list(reversed(self._by_blob.values()))

    def get(self, incident_id: int) -> Incident | None:
        return self._by_id.get(incident_id)

    def reject(self) -> None:
        self.rejected += 1
        self.version += 1

    def add(self, blob: bytes, info: EmergencyInfo, received_unix: float) -> Incident:
        incident = Incident(self._next_id, received_unix, info)
        self._next_id += 1
        self._by_blob[blob] = incident
        self._by_id[incident.id] = incident
        while len(self._by_blob) > self.max_reports:
            _, dropped = self._by_blob.popitem(last=False)
            del self._by_id[dropped.id]
        self.version += 1
        return incident

    def move(self, incident: Incident, to: Status, operator: str, now: float) -> None:
        if to not in NEXT[incident.status]:
            raise TransitionError(f"incident is already {incident.status.value}")
        incident.status = to
        incident.log.append(Action(now, operator, to))
        self.version += 1

    def kpis(self) -> dict:
        incidents = list(self._by_blob.values())
        open_ = [i for i in incidents if i.status is not Status.RESOLVED]
        waits = [i.acknowledged_unix - i.received_unix for i in incidents
                 if i.acknowledged_unix is not None]
        return {
            "open": len(open_),
            "unacknowledged": sum(i.status is Status.NEW for i in incidents),
            "total": len(incidents),
            "by_class": {c.name: sum(i.info.event_class is c for i in open_)
                         for c in REPORTED_CLASSES},
            "mean_ack_s": sum(waits) / len(waits) if waits else None,
            "rejected": self.rejected,
        }
