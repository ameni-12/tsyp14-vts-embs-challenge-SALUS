"""sniff_privacy: a passive capture of every clear frame during cardiac runs and seizure runs, then a
test of whether the two sets of captures can be told apart from clear fields alone.

Method. Each run becomes a feature vector (frame count and length per ID, confidence mean/max/min,
distinct health masks, fault values, distinct states). Structural fields (ID set, state sequence,
value sets) must be identical across classes. Each numeric feature gets an exact two-sided
permutation test on the class difference of means, Bonferroni-corrected. Frame timing is NOT
analysed. Power is limited by the number of runs: a pass means no leak large enough to see in
`runs` captures, not a proof of indistinguishability. It also checks that 0x1A1 (and any
report-sized frame) never shows up on the chassis segment.
"""

from __future__ import annotations

import itertools
import random
import statistics
from dataclasses import dataclass, field
from typing import Any

import can

from salus.attacks.core import Attacker, AttackOptions, AttackResult, Frame
from salus.protocol.ids import SEALED_LEN, CanId
from salus.protocol.messages import DmsStatus
from salus.protocol.secure_frame import FRAME_LEN

ALPHA = 0.01
LABELS = ("cardiac", "seizure")
_EXACT_LIMIT = 60000


@dataclass
class Capture:
    dms: list[Frame] = field(default_factory=list)
    chassis: list[Frame] = field(default_factory=list)


def _statuses(frames: list[Frame]) -> list[DmsStatus]:
    out = []
    for f in frames:
        if f.can_id == CanId.DMS_STATUS and len(f.data) == FRAME_LEN and not f.extended:
            try:
                out.append(DmsStatus.unpack(f.data[:7]))
            except ValueError:
                continue
    return out


def features(cap: Capture) -> tuple[dict[str, float], dict[str, Any]]:
    """Numeric features for the permutation tests and structural (set-valued) features."""
    num: dict[str, float] = {}
    ids = sorted({f.can_id for f in cap.dms if not f.extended and not f.remote})
    for ident in ids:
        frames = [f for f in cap.dms if f.can_id == ident and not f.extended]
        num[f"count_0x{ident:03X}"] = len(frames)
        num[f"maxlen_0x{ident:03X}"] = max(len(f.data) for f in frames)
    st = _statuses(cap.dms)
    if st:
        conf = [s.confidence_pct for s in st]
        num.update(conf_mean=statistics.fmean(conf), conf_max=max(conf), conf_min=min(conf))
        num["health_masks"] = len({tuple(sorted(s.healthy)) for s in st})
        num["fault_max"] = max(s.fault for s in st)
    seq = tuple(k for k, _ in itertools.groupby(int(s.state) for s in st))
    struct = {"ids": tuple(ids), "state_sequence": seq,
              "health_values": frozenset(tuple(sorted(s.healthy)) for s in st),
              "fault_values": frozenset(s.fault for s in st)}
    return num, struct


def permutation_p(a: list[float], b: list[float], rng: random.Random) -> float:
    pooled, n = a + b, len(a)
    obs = abs(statistics.fmean(a) - statistics.fmean(b))
    if obs == 0:
        return 1.0
    total = _comb(len(pooled), n)
    if total <= _EXACT_LIMIT:
        splits: Any = itertools.combinations(range(len(pooled)), n)
    else:
        splits = (rng.sample(range(len(pooled)), n) for _ in range(_EXACT_LIMIT))
        total = _EXACT_LIMIT
    hits = 0
    for idx in splits:
        chosen = set(idx)
        ga = [pooled[i] for i in chosen]
        gb = [pooled[i] for i in range(len(pooled)) if i not in chosen]
        if abs(statistics.fmean(ga) - statistics.fmean(gb)) >= obs - 1e-9:
            hits += 1
    return hits / total


def _comb(n: int, k: int) -> int:
    from math import comb
    return comb(n, k)


def analyse(runs: dict[str, list[Capture]], seed: int) -> dict[str, Any]:
    feats = {lab: [features(c) for c in runs[lab]] for lab in LABELS}
    structural = []
    for key in ("ids", "state_sequence", "health_values", "fault_values"):
        sets = {lab: {_hashable(s[key]) for _, s in feats[lab]} for lab in LABELS}
        if key in ("ids", "state_sequence") and sets[LABELS[0]] != sets[LABELS[1]]:
            structural.append(key)
        if key in ("health_values", "fault_values"):
            union = {lab: set().union(*[s[key] for _, s in feats[lab]]) for lab in LABELS}
            if union[LABELS[0]] != union[LABELS[1]]:
                structural.append(key)
    names = sorted({n for lab in LABELS for f, _ in feats[lab] for n in f})
    rng = random.Random(seed)
    pvals = {}
    for name in names:
        a = [f.get(name, 0.0) for f, _ in feats[LABELS[0]]]
        b = [f.get(name, 0.0) for f, _ in feats[LABELS[1]]]
        pvals[name] = permutation_p(a, b, rng)
    corrected = ALPHA / max(1, len(names))
    return {"structural_differences": structural, "p_values": {k: round(v, 5) for k, v in pvals.items()},
            "alpha_per_feature": corrected,
            "significant_features": sorted(k for k, v in pvals.items() if v <= corrected)}


def _hashable(value: Any) -> Any:
    return value if isinstance(value, (tuple, frozenset, int)) else tuple(value)


def _drain_all(bus: can.BusABC | None) -> list[Frame]:
    out: list[Frame] = []
    while bus is not None and (msg := bus.recv(timeout=0)) is not None:
        out.append(Frame.of(msg))
    return out


def sniff_privacy(bus: can.BusABC, opts: AttackOptions) -> AttackResult:
    att = Attacker(bus, opts)  # passive: sends nothing
    runs: dict[str, list[Capture]] = {lab: list(opts.captures.get(lab, [])) for lab in LABELS}
    if opts.scenarios:
        for lab in LABELS:
            for i in range(opts.runs):
                _drain_all(bus)
                _drain_all(opts.far_bus)
                opts.scenarios[lab](i)
                runs[lab].append(Capture(_drain_all(bus), _drain_all(opts.far_bus)))
    if not all(runs[lab] for lab in LABELS):
        raise ValueError("sniff_privacy needs opts.scenarios or opts.captures for 'cardiac' and 'seizure'")
    result = analyse(runs, opts.seed)
    n = min(len(runs[lab]) for lab in LABELS)
    seen: dict[str, int] = {}
    chassis_1a1 = chassis_48 = 0
    for lab in LABELS:
        for cap in runs[lab]:
            for f in cap.dms:
                key = f"0x{f.can_id:03X}"
                seen[key] = seen.get(key, 0) + 1
            chassis_1a1 += sum(1 for f in cap.chassis if f.can_id == CanId.EMERGENCY_INFO)
            chassis_48 += sum(1 for f in cap.chassis if len(f.data) == SEALED_LEN)
    sig = result["significant_features"] or "none"
    sig_line = f"significant features at alpha {result['alpha_per_feature']:.1e}: {sig}"
    evidence = [f"{n} runs per class; frame timing not analysed",
                f"structural differences: {result['structural_differences'] or 'none'}",
                sig_line,
                f"0x1A1 on the chassis segment: {chassis_1a1} (report-sized frames there: {chassis_48})"]
    if n < 4:
        evidence.append("WEAK: fewer than 4 runs per class, the tests have almost no power")
    held = not result["structural_differences"] and not result["significant_features"] \
        and chassis_1a1 == 0 and chassis_48 == 0
    observed = {"runs_per_class": n, "clear_frames_seen": seen, "chassis_0x1A1_frames": chassis_1a1,
                "chassis_48_byte_frames": chassis_48, **result}
    return AttackResult("sniff_privacy", att.sent, observed, held, evidence)
