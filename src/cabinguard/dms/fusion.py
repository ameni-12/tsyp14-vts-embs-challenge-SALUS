"""Quality-weighted late fusion in two layers, as in the Phase 1 paper (sections IV-B, IV-C).

Layer A (whether): each sensor family gets a score from its usable sources, weighted by signal
quality. A stop may be asked for only when the combined score reaches LAYER_A_THRESHOLD and at
least MIN_FAMILIES independent sensor families each reach FAMILY_THRESHOLD.

Layer B (why): the hints of the firing evidence choose C1, C2 or C3. It never changes Layer A's
answer; it feeds only the sealed emergency report and the first-aid card.

A source that is missing, stale or of low quality contributes nothing: it is never read as a
sign of incapacitation.
"""

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from cabinguard.protocol.ids import (
    FAMILY_THRESHOLD,
    LAYER_A_THRESHOLD,
    MIN_FAMILIES,
    EventClass,
    Family,
)
from cabinguard.protocol.interfaces import Evidence, Hint

STALE_S = 2.0  # evidence older than this counts as quality 0
MIN_QUALITY = 0.5  # prototype value: below it a source is excluded, as the paper requires

# The paper says sources are "weighted by SQI" and gives no per-family weights, so every family
# weighs the same and only signal quality shifts the balance.
FAMILY_WEIGHTS: Mapping[Family, float] = {family: 1.0 for family in Family}

# Families that count towards the two-family rule and towards DEGRADED. Responsiveness (the
# driver prompt) is not an independent sensor: it adds to the score and can cancel, no more.
TRIGGER_FAMILIES = frozenset({Family.CARDIAC, Family.MOTION, Family.VEHICLE})

_DIGITS = 6  # scores are rounded so that a threshold compares exactly, not through float dust


@dataclass(frozen=True)
class FamilyScore:
    score: float
    quality: float  # best usable source; 0 when the family has none
    fired: bool


@dataclass(frozen=True)
class Decision:
    score: float
    families: Mapping[Family, FamilyScore]
    triggered: bool
    event_class: EventClass
    response_t: float | None  # time of the latest fresh driver response
    lost_sensor: str | None  # a source (or family) missing from the two-family rule

    @property
    def firing(self) -> frozenset[Family]:
        return frozenset(f for f, s in self.families.items() if s.fired)

    @property
    def healthy(self) -> frozenset[Family]:
        return frozenset(f for f, s in self.families.items() if s.quality > 0.0)

    @property
    def healthy_count(self) -> int:
        return len(self.healthy & TRIGGER_FAMILIES)

    @property
    def confidence_pct(self) -> int:
        return round(self.score * 100)


def fuse(evidence: Iterable[Evidence], now: float) -> Decision:
    """Combine the latest reading of every source into one decision. Pure."""
    by_family: dict[Family, list[Evidence]] = {family: [] for family in Family}
    for item in evidence:
        by_family[item.family].append(item)
    usable = {family: [e for e in items if _usable(e, now)] for family, items in by_family.items()}

    families: dict[Family, FamilyScore] = {}
    for family, items in usable.items():
        total = sum(e.sqi for e in items)
        if total <= 0.0:
            families[family] = FamilyScore(0.0, 0.0, False)
            continue
        score = round(sum(e.sqi * e.score for e in items) / total, _DIGITS)
        families[family] = FamilyScore(score, max(e.sqi for e in items), score >= FAMILY_THRESHOLD)

    weight = sum(FAMILY_WEIGHTS[f] * s.quality for f, s in families.items())
    combined = sum(FAMILY_WEIGHTS[f] * s.quality * s.score for f, s in families.items())
    score = round(combined / weight, _DIGITS) if weight > 0.0 else 0.0

    firing = {f for f, s in families.items() if s.fired}
    triggered = score >= LAYER_A_THRESHOLD and len(firing & TRIGGER_FAMILIES) >= MIN_FAMILIES
    event_class = EventClass.C0_NORMAL
    if triggered:
        event_class = classify(e.hint for f in firing for e in usable[f]
                               if e.score >= FAMILY_THRESHOLD)

    responses = [e.t for items in usable.values() for e in items if e.hint is Hint.RESPONDED]
    return Decision(score, families, triggered, event_class, max(responses, default=None),
                    _lost_sensor(families, by_family))


def classify(hints: Iterable[Hint]) -> EventClass:
    """Layer B. A pulse that vanished points to C1, rhythmic movement to C2; both or neither
    leaves the cause open (C3), which still keeps the stop."""
    seen = set(hints)
    cardiac = Hint.PULSE_LOSS in seen
    seizure = Hint.RHYTHMIC_MOTION in seen
    if cardiac and not seizure:
        return EventClass.C1_CARDIAC
    if seizure and not cardiac:
        return EventClass.C2_SEIZURE
    return EventClass.C3_UNCERTAIN


def _usable(item: Evidence, now: float) -> bool:
    return now - item.t <= STALE_S and item.sqi >= MIN_QUALITY


def _lost_sensor(families: Mapping[Family, FamilyScore],
                 by_family: Mapping[Family, list[Evidence]]) -> str | None:
    for family in sorted(TRIGGER_FAMILIES):
        if families[family].quality > 0.0:
            continue
        seen = by_family[family]
        return max(seen, key=lambda e: e.t).source if seen else family.name.lower()
    return None


class EvidenceStore:
    """The EvidenceSink the sensor adapters write to: the latest Evidence of each source."""

    def __init__(self, clock: Callable[[], float], *, max_sources: int = 32) -> None:
        self._clock = clock
        self._max_sources = max_sources
        self._latest: dict[tuple[Family, str], Evidence] = {}

    def put(self, evidence: Evidence) -> None:
        if not isinstance(evidence, Evidence):
            raise TypeError(f"expected Evidence, got {type(evidence).__name__}")
        if not math.isfinite(evidence.t):
            raise ValueError("evidence time must be a finite number")
        now = self._clock()
        if evidence.t > now:  # a timestamp from the future would never go stale
            evidence = Evidence(evidence.family, evidence.source, now, evidence.score,
                                evidence.sqi, evidence.hint)
        key = (evidence.family, evidence.source)
        current = self._latest.get(key)
        if current is None and len(self._latest) >= self._max_sources:
            raise ValueError(f"more than {self._max_sources} evidence sources")
        if current is None or evidence.t >= current.t:
            self._latest[key] = evidence

    def latest(self) -> tuple[Evidence, ...]:
        return tuple(self._latest.values())

    def decide(self) -> Decision:
        return fuse(self._latest.values(), self._clock())
