"""Synthetic sensor histories for training and testing the prediction models.

Every history goes through the same TemporalInvestigator as live readings, so the models learn
from exactly the features they see in operation.
"""

import random
import statistics

import numpy as np

from netpulse.head.temporal_investigator import TemporalInvestigator

LEAD_TICKS = 10  # "will escalate" means CRITICAL within this many ticks (1 tick = 1 s)
HORIZON_TICKS = 40  # time-to-critical is only estimated this far ahead
BASELINE, WARNING_AT, CRITICAL_AT = 50.0, 70.0, 85.0


def simulate_run(run_id, ticks, rng):
    """One sensor that alternates between normal noise, random spikes and real escalations."""
    value, mode, remaining, target = BASELINE, "normal", 0, None
    rows = []
    for tick in range(ticks):
        if mode == "normal" and remaining <= 0:
            mode = rng.choice(["normal", "normal", "escalating", "noise_spike"])
            remaining = rng.randint(20, 45)
            if mode == "escalating":
                target = rng.uniform(CRITICAL_AT + 2, CRITICAL_AT + 20)
        if mode == "escalating":
            value += (target - value) * rng.uniform(0.08, 0.18) + rng.uniform(-0.3, 0.3)
        elif mode == "noise_spike":
            value += rng.uniform(-3, 3)
        else:
            value += rng.uniform(-0.5, 0.5)
        value = max(0.0, value)
        remaining -= 1
        if remaining <= 0 and mode != "normal":
            mode, remaining = "normal", rng.randint(10, 30)
            value = BASELINE + rng.uniform(-2, 2)
        decision = "NORMAL"
        if value >= WARNING_AT:
            decision = "CRITICAL" if value >= CRITICAL_AT else "WARNING"
        rows.append({"run_id": run_id, "tick": tick, "value": value, "decision": decision})
    return rows


def simulate(runs=120, ticks=150, seed=0):
    rng = random.Random(seed)
    return [simulate_run(i, ticks, random.Random(rng.randint(0, 2**31))) for i in range(runs)]


def ticks_to_critical(run, index):
    """Ticks until this run is next CRITICAL, or None if that is beyond the horizon."""
    for ahead, row in enumerate(run[index : index + HORIZON_TICKS + 1]):
        if row["decision"] == "CRITICAL":
            return ahead
    return None


def build(runs):
    """(features, will_escalate, ticks_to_critical, run ids), one row per tick."""
    features, distances, run_ids = [], [], []
    for run in runs:
        investigator = TemporalInvestigator(
            persistent_after_s=5, recurrence_window_s=30, escalation_slope_eps=0.3
        )
        for index, row in enumerate(run):
            trend = investigator.investigate(
                "sensor", float(row["tick"]), row["decision"], row["value"]
            )
            features.append(
                [
                    trend["duration_s"],
                    trend["recurrence_count"],
                    abs(trend["slope"] or 0.0),
                    trend["risk_score"],
                    row["value"],
                ]
            )
            distances.append(ticks_to_critical(run, index))
            run_ids.append(row["run_id"])
    features = np.array(features, dtype=float)
    values = features[:, 4].tolist()
    features[:, 4] = (features[:, 4] - statistics.mean(values)) / statistics.pstdev(values)
    escalates = np.array([d is not None and 0 < d <= LEAD_TICKS for d in distances], dtype=int)
    return features, escalates, distances, np.array(run_ids)


def training_rows(run_ids, held_out=0.3, seed=0):
    """Mask for training. Whole runs are held out, so near-identical neighbours cannot leak."""
    runs = sorted(set(run_ids.tolist()))
    random.Random(seed).shuffle(runs)
    test_runs = set(runs[: max(1, int(len(runs) * held_out))])
    return np.array([run not in test_runs for run in run_ids])
