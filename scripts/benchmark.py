"""Reproducible benchmark of the whole CabinGuard stack on the virtual bus.

    .venv/bin/python scripts/benchmark.py [--seeds 20] [--json results.json]

Everything is seeded and runs on a simulated clock (10 ms steps), so the same command prints
the same numbers on any machine; only the "cost per frame" block depends on the CPU.
What is real: signal processing, fusion, state machine, secured frames, gateway, ECU, vehicle
model, emergency centre. What is not: the sensor signals, which are synthetic (sensors/synth.py),
so the detection figures say nothing about accuracy on people.
"""

import argparse
import asyncio
import functools
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ["CABINGUARD_BUS"] = "virtual"
_STATE = tempfile.TemporaryDirectory(prefix="cabinguard-bench-")
os.environ["CABINGUARD_STATE_DIR"] = _STATE.name
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "integration"))

from integration_lab import Lab
from integration_stack import STEP_S, Stack

from cabinguard.attacks import ATTACKS
from cabinguard.protocol.ids import CanId, SystemState
from cabinguard.protocol.secure_frame import FrameError, Receiver, Sender
from cabinguard.sensors import synth

S = SystemState
ONSET_S = 20.0
EVENTS = {
    "cardiac": ("C1_CARDIAC", lambda seed, t0: (
        synth.ppg_pulse_loss(80.0, loss_at_s=ONSET_S, seed=seed, t0=t0),
        synth.imu_collapse(80.0, collapse_at_s=ONSET_S + 1.0, seed=seed, t0=t0))),
    "seizure": ("C2_SEIZURE", lambda seed, t0: (
        synth.ppg_motion_artifact(80.0, seed=seed, t0=t0),
        synth.imu_rhythmic(80.0, onset_s=ONSET_S, seed=seed, t0=t0))),
}
NORMAL_S = 120.0


def fresh_state() -> None:
    """Each run gets its own keys and trip counters, as each test does."""
    directory = Path(_STATE.name) / f"run-{len(os.listdir(_STATE.name))}"
    directory.mkdir()
    os.environ["CABINGUARD_STATE_DIR"] = str(directory)


def spread(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": round(statistics.median(values), 2),
            "min": round(min(values), 2), "max": round(max(values), 2)}


async def medical_event(label: str, seed: int) -> dict:
    expected, signals = EVENTS[label]
    fresh_state()
    stack = Stack()
    try:
        stack.feed_phone(*signals(seed, stack.clock()))
        stack.run(ONSET_S)
        early = bool(set(stack.states) & {S.ALERT, S.VERIFICATION, S.MRM_REQUESTED})
        stack.driver_active = False
        distance_m, stopped = 0.0, False
        for _ in range(round(55.0 / STEP_S)):
            stack.step()
            if S.DECELERATING in stack.states:
                distance_m += stack.model.speed_kmh / 3.6 * STEP_S
            if stack.state is S.STOPPED:
                stopped = True
                break
        out = {"stopped": stopped, "alert_before_onset": early}
        if stopped:
            stack.run(0.5)
            out |= {
                "class_correct": expected in await stack.psap_page(),
                "onset_to_alert_s": stack.when(S.ALERT) - ONSET_S,
                "alert_to_request_s": stack.when(S.MRM_REQUESTED) - stack.when(S.ALERT),
                "request_to_accept_s": stack.when(S.DECELERATING) - stack.when(S.MRM_REQUESTED),
                "braking_s": stack.when(S.STOPPED) - stack.when(S.DECELERATING),
                "braking_distance_m": distance_m,
                "peak_decel_ms2": -stack.min_speed_step / 3.6 / STEP_S,
            }
        return out
    finally:
        await stack.close()


async def normal_drive(seed: int, road: float) -> dict:
    fresh_state()
    stack = Stack()
    try:
        t0 = stack.clock()
        stack.feed_phone(synth.ppg_normal(NORMAL_S, seed=seed, t0=t0),
                         synth.imu_steering(NORMAL_S, seed=seed, t0=t0, road=road))
        stack.run(NORMAL_S)
        return {"alerts": stack.states.count(S.ALERT),
                "stops": stack.states.count(S.DECELERATING)}
    finally:
        await stack.close()


def frame_cost() -> dict:
    key, payload, n = bytes(range(16)), bytes(7), 2000
    tx, rx = Sender(key, CanId.DMS_STATUS, trip=1), Receiver(key, CanId.DMS_STATUS)
    start = time.perf_counter()
    frames = [tx.seal(payload) for _ in range(n)]
    sealed = time.perf_counter()
    for frame in frames:
        rx.open(frame)
    opened = time.perf_counter()
    forged = Sender(bytes(16), CanId.DMS_STATUS, trip=1).seal(payload)
    for _ in range(n):
        try:
            rx.open(forged)
        except FrameError:
            pass
    rejected = time.perf_counter()
    return {"seal_us": round((sealed - start) / n * 1e6, 1),
            "open_us": round((opened - sealed) / n * 1e6, 1),
            "reject_forged_us": round((rejected - opened) / n * 1e6, 1)}


async def attacks() -> dict:
    out = {}
    runs = [(name, "no key") for name in ATTACKS if name != "sniff_privacy"]
    runs += [("skip_warning", "stolen key"), ("permit_guess", "stolen key"),
             ("sniff_privacy", "listening only")]
    for name, mode in runs:
        fresh_state()
        lab = Lab()
        try:
            lab.stack.run(2.0)
            lab.freeze_after_event = name == "tamper"
            if name == "sniff_privacy":
                opts = lab.options(runs=8, scenarios={
                    label: functools.partial(lab.medical_run, label)
                    for label in ("cardiac", "seizure")})
            else:
                opts = lab.compromised() if mode == "stolen key" else lab.options()
            result = ATTACKS[name](lab.attacker_bus, opts)
            out[f"{name} ({mode})"] = row = {"defence_held": result.held,
                                             "frames_sent": result.frames_sent}
            if name != "sniff_privacy":  # its last run ends in a genuine stop
                row |= {"stop_in_force": lab.stack.ecu.command.active,
                        "dms_locked_out": lab.stack.ecu.distrusted}
        finally:
            await lab.close()
    return out


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seeds", type=int, default=20, help="runs per condition (default 20)")
    parser.add_argument("--json", type=Path, help="also write the results to this file")
    args = parser.parse_args()
    if not 1 <= args.seeds <= 500:
        parser.error("--seeds must be 1..500")
    seeds = range(args.seeds)
    results: dict = {"seeds": args.seeds, "step_s": STEP_S, "events": {}, "normal_driving": {}}

    for label in EVENTS:
        runs = [await medical_event(label, seed) for seed in seeds]
        done = [run for run in runs if run["stopped"]]
        results["events"][label] = {
            "runs": len(runs), "stopped": len(done),
            "class_correct": sum(run["class_correct"] for run in done),
            "alert_before_onset": sum(run["alert_before_onset"] for run in runs),
            **{key: spread([run[key] for run in done])
               for key in ("onset_to_alert_s", "alert_to_request_s", "request_to_accept_s",
                           "braking_s", "braking_distance_m", "peak_decel_ms2")}}
    for name, road in (("ordinary road", 1.0), ("rough road", 3.0)):
        runs = [await normal_drive(seed, road) for seed in seeds]
        results["normal_driving"][name] = {
            "runs": len(runs), "minutes": round(len(runs) * NORMAL_S / 60, 1),
            "alerts": sum(run["alerts"] for run in runs),
            "stops": sum(run["stops"] for run in runs)}
    results["attacks"] = await attacks()
    results["frame_cost_this_cpu"] = frame_cost()

    print(json.dumps(results, indent=2))
    if args.json:
        args.json.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
