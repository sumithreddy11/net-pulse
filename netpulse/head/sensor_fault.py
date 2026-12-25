"""Finds sensors that lie without leaving their limits: stuck, jumping or flapping.

A sensor is checked if its profile has a "plausibility" block:

    max_rate_per_s            largest believable change per second
    stuck_window, stuck_eps   stuck if this many samples stay within this range
    chatter_window_s, chatter_max_transitions
                              for states: too many changes within this time
"""

import math
from collections import deque

FAULT_STUCK = "SENSOR_FAULT_STUCK"
FAULT_RATE = "SENSOR_FAULT_IMPLAUSIBLE_RATE"
FAULT_CHATTER = "SENSOR_FAULT_CHATTER"

HISTORY_LENGTH = 150  # has to be longer than any stuck_window
NOISE_MARGIN = 8.0

CATALOG_NAMES = {
    "numeric": {
        "max_rate_of_change_per_s": "max_rate_per_s",
        "stuck_window_s": "stuck_window",
        "stuck_epsilon": "stuck_eps",
    },
    "categorical": {
        "chatter_window_s": "chatter_window_s",
        "chatter_max_transitions": "chatter_max_transitions",
    },
}


class HistoryStore:
    """The latest samples of every sensor or channel."""

    def __init__(self):
        self._samples = {}

    def append(self, key, timestamp, value):
        samples = self._samples.setdefault(key, deque(maxlen=HISTORY_LENGTH))
        samples.append((timestamp, value))
        return samples


def rate_limit(limits, dt):
    """Noise does not shrink when samples are closer together, so its apparent rate grows. The
    limit follows it; otherwise faster sampling would itself look like a fault."""
    configured, stuck_eps = limits.get("max_rate_per_s"), limits.get("stuck_eps")
    if configured is None or not stuck_eps:
        return configured
    return max(configured, NOISE_MARGIN * stuck_eps * 4 * math.sqrt(2) / dt)


def check_numeric(limits, samples):
    if len(samples) >= 2:
        (before, old), (now, new) = samples[-2], samples[-1]
        dt = now - before
        limit = rate_limit(limits, dt) if dt > 0 else None
        if limit is not None and abs(new - old) / dt > limit:
            return FAULT_RATE, (
                f"changed {abs(new - old):.3g} in {dt:.2f}s (limit {limit:.3g}/s); "
                "check wiring and interference"
            )
    window = limits.get("stuck_window", 6)
    if len(samples) >= window:
        recent = [value for _, value in list(samples)[-window:]]
        if max(recent) - min(recent) < limits.get("stuck_eps", 1e-9):
            return FAULT_STUCK, (
                f"flat within {limits.get('stuck_eps')} over {window} samples; "
                "the probe may be stuck, blocked or disconnected"
            )
    return None, None


def check_categorical(limits, samples):
    window = limits.get("chatter_window_s", 5.0)
    allowed = limits.get("chatter_max_transitions", 3)
    now = samples[-1][0]
    states = [state for timestamp, state in samples if now - timestamp <= window]
    changes = sum(a != b for a, b in zip(states, states[1:]))
    if changes >= allowed:
        return FAULT_CHATTER, f"{changes} state changes within {window}s (limit {allowed})"
    return None, None


def check_plausibility(profile, key, value, timestamp, history):
    """(SENSOR_FAULT_* code, reason), or (None, None) if the reading is plausible."""
    limits = profile.get("plausibility")
    if not limits:
        return None, None
    samples = history.append(key, timestamp, value)
    if profile["type"] == "numeric":
        return check_numeric(limits, samples)
    return check_categorical(limits, samples)


def translate_catalog_plausibility(catalog_block, profile_type):
    """The sensor catalog uses longer names for these limits than the sensor profiles do."""
    names = CATALOG_NAMES.get(profile_type, {})
    return {
        names[key]: value
        for key, value in (catalog_block or {}).items()
        if key in names and value is not None
    }
