"""Decides, before a run starts, which sensors will misbehave and how.

The plan is written to disk first and the senders only receive their part of it, so it is an
independent record of what was simulated. The same seed always gives the same plan.
"""

import json
import random
import time
from pathlib import Path

from netpulse.sensors.scenarios import FAULT_SCENARIOS


def assign(sensor_ids, seed, fault_fraction=0.0):
    """{sensor id: scenario}; the given fraction of sensors gets a random fault."""
    if not 0 <= fault_fraction <= 1:
        raise ValueError("The fault fraction must be between 0 and 1")
    rng = random.Random(seed)
    ordered = sorted(sensor_ids)
    faulty = set(rng.sample(ordered, round(len(ordered) * fault_fraction)))
    faults = sorted(FAULT_SCENARIOS)
    return {sid: rng.choice(faults) if sid in faulty else "normal" for sid in ordered}


def write(path, sensor_ids, seed, fault_fraction=0.0):
    plan = {
        "created_at": time.time(),
        "seed": seed,
        "fault_fraction": fault_fraction,
        "assignments": assign(sensor_ids, seed, fault_fraction),
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, indent=2) + "\n")
    return plan
