"""Check the UNVALIDATED sensor thresholds against recordings made on your own hardware.

    python -m salus --record rec/       drive normally (or let a volunteer act out an event)
    python scripts/calibrate.py rec/ --label normal

Each recording is replayed through the real processors (PpgProcessor, MotionProcessor) every
0.5 s, as in the car, and the signal features behind each threshold are measured.

  label normal   any window whose evidence reaches the family threshold is a false alarm, and
                 each threshold gets a verdict: "ok" when normal driving stays well clear of
                 it, "too close" otherwise, with a suggested value that restores the margin.
  label event    a volunteer acting out an event (slumping, rhythmic shaking, a finger
                 lifted to stop the pulse): reports how many windows detected it.

Suggestions are only a starting point: change a threshold in the code, with its source written
next to it, after looking at the recording, and re-run the benchmark.
"""

from pathlib import Path

import numpy as np

from salus.protocol.ids import FAMILY_THRESHOLD
from salus.sensors import motion, ppg
from salus.sensors.recorder import load

STEP_S = 0.5
MARGIN = 2.0  # a threshold should sit at least twice as far as normal driving goes


def _concat(batches, channels):
    fs = batches[0].fs
    data = {c: np.concatenate([np.asarray(b.channels[c], float) for b in batches]) for c in channels
            if all(c in b.channels for b in batches)}
    return fs, data


def _pct(values) -> dict:
    v = np.asarray([x for x in values if x is not None and np.isfinite(x)], float)
    if not len(v):
        return {"p1": None, "p50": None, "p99": None}
    return {"p1": round(float(np.percentile(v, 1)), 3), "p50": round(float(np.median(v)), 3),
            "p99": round(float(np.percentile(v, 99)), 3)}


def _replay(processor, batches) -> list:
    """Evidence every STEP_S, pushing each batch once its time has come."""
    out, i = [], 0
    t, end = batches[0].t + STEP_S, batches[-1].t + batches[-1].n / batches[-1].fs
    while t <= end:
        while i < len(batches) and batches[i].t <= t:
            processor.push(batches[i])
            i += 1
        out.append(processor.evaluate(t))
        t += STEP_S
    return out


def _counts(evidence) -> dict:
    firing = sum(1 for e in evidence if e.sqi > 0 and e.score >= FAMILY_THRESHOLD)
    return {"windows": len(evidence), "false_alarm_windows": firing, "detected_windows": firing}


def _check(name: str, current: float, observed: float | None, *, upper: bool,
           margin: float = MARGIN) -> dict:
    """upper: normal driving must stay below current / margin; else above current * margin."""
    if observed is None:
        return {"name": name, "current": current, "observed": None, "verdict": "no data",
                "suggested": None}
    if upper:
        ok = observed * margin <= current
        suggested = current if ok else round(observed * margin, 3)
    else:
        ok = observed >= current * margin
        suggested = current if ok else round(observed / margin, 3)
    return {"name": name, "current": current, "observed": round(observed, 3),
            "verdict": "ok" if ok else "too close", "suggested": suggested}


def _ppg_report(batches, label: str) -> dict:
    fs, data = _concat(batches, ("red",))
    x, n = data["red"], int(ppg.WINDOW_S * fs)
    feats = [ppg.analyse_window(x[end - n:end], fs) for end in range(n, len(x) + 1, int(STEP_S * fs))]
    report = {"kind": "ppg", **_counts(_replay(ppg.PpgProcessor("calibration"), batches)),
              "contact_level": _pct([f.dc for f in feats]),
              "heart_rate_bpm": _pct([f.hr_bpm for f in feats]),
              "pulse_to_level": _pct([f.ac / f.dc for f in feats if f.dc > 1.0])}
    report["checks"] = [] if label != "normal" else [
        # A finger on the sensor must read full contact quality (above HIGH) with room to spare,
        # and stay well above LOW, where contact quality reaches zero.
        _check("CONTACT_DC_HIGH", ppg.CONTACT_DC_HIGH, report["contact_level"]["p1"],
               upper=False, margin=1.1),
        _check("CONTACT_DC_LOW", ppg.CONTACT_DC_LOW, report["contact_level"]["p1"],
               upper=False, margin=1.4),
        _check("MOTION_AC_RATIO", ppg.MOTION_AC_RATIO, report["pulse_to_level"]["p99"], upper=True),
    ]
    return report


def _imu_report(batches, label: str) -> dict:
    fs, data = _concat(batches, motion.ACC)
    acc, n = np.column_stack([data[c] for c in motion.ACC]), int(motion.RHYTHM_WINDOW_S * fs)
    rhythm = [motion.rhythm_features(acc[end - n:end], fs)
              for end in range(n, len(acc) + 1, int(STEP_S * fs))]
    report = {"kind": "imu", **_counts(_replay(motion.MotionProcessor("calibration"), batches)),
              "rhythm_band_rms": _pct([r[0] for r in rhythm]),
              "rhythm_dominance": _pct([r[1] for r in rhythm])}
    report["checks"] = [] if label != "normal" else [
        _check("RHYTHM_RMS_MIN", motion.RHYTHM_RMS_MIN, report["rhythm_band_rms"]["p99"],
               upper=True),
    ]
    return report


def analyse(directory: Path, label: str = "normal") -> dict:
    """{recording name: report} for every DIR/*.jsonl recording."""
    if label not in ("normal", "event"):
        raise ValueError("label is normal or event")
    reports = {}
    for path in sorted(Path(directory).glob("*.jsonl")):
        batches = load(path)
        if not batches:
            continue
        kind = batches[0].kind
        same = [b for b in batches if b.kind == kind]
        reports[path.stem] = (_ppg_report if kind == "ppg" else _imu_report)(same, label)
        reports[path.stem]["label"] = label
    return reports


def render(reports: dict) -> str:
    lines = []
    for name, r in reports.items():
        lines.append(f"{name} ({r['kind']}, {r['label']}, {r['windows']} windows of {STEP_S} s)")
        if r["label"] == "normal":
            lines.append(f"  false alarms: {r['false_alarm_windows']} windows")
        else:
            lines.append(f"  event detected in {r['detected_windows']} windows")
        for key in ("contact_level", "heart_rate_bpm", "pulse_to_level", "rhythm_band_rms",
                    "rhythm_dominance"):
            if key in r:
                p = r[key]
                lines.append(f"  {key}: p1 {p['p1']}  median {p['p50']}  p99 {p['p99']}")
        for c in r["checks"]:
            hint = "" if c["verdict"] == "ok" else f"  -> suggested {c['suggested']}"
            lines.append(f"  {c['name']}: current {c['current']}, observed {c['observed']}: "
                         f"{c['verdict']}{hint}")
    return "\n".join(lines) or "no recordings found"
