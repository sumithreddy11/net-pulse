"""Adaptive monitoring: the busier the watched links are, the more often switches are polled.

Shared by the controller and the dashboard, so both use the same limits. The settings come from
adaptive.json; each of them can be overridden with an environment variable (see ENVIRONMENT).
"""

import json
import math
import os
import time

from netpulse import paths
from netpulse.core.files import read_json, write_json

DEFAULTS = {
    "link_capacity_mbps": 100.0,
    "low_threshold": 20.0,
    "high_threshold": 70.0,
    "switch": 5,
    "ports": [1],
    "intervals": {"LOW": 5, "MEDIUM": 3, "HIGH": 1},
    # Slowing down again needs this many percentage points and seconds more than speeding up.
    "hysteresis_pct": 3.0,
    "min_dwell_seconds": 10.0,
}
ENVIRONMENT = {
    "SDN_LINK_CAPACITY_MBPS": ("link_capacity_mbps", float),
    "SDN_LOW_THRESHOLD": ("low_threshold", float),
    "SDN_HIGH_THRESHOLD": ("high_threshold", float),
    "SDN_ADAPTIVE_SWITCH": ("switch", int),
    "SDN_ADAPTIVE_PORTS": ("ports", lambda text: [int(port) for port in text.split(",")]),
    "SDN_HYSTERESIS_PCT": ("hysteresis_pct", float),
    "SDN_MIN_DWELL_SECONDS": ("min_dwell_seconds", float),
}
STATES = ("LOW", "MEDIUM", "HIGH")


def load_config(path=None):
    config = json.loads(json.dumps(DEFAULTS))
    path = path or os.environ.get("SDN_ADAPTIVE_CONFIG") or paths.config("adaptive")
    configured = read_json(os.path.expanduser(path)) or {}
    config.update({key: value for key, value in configured.items() if key in config})
    for name, (key, convert) in ENVIRONMENT.items():
        try:
            if name in os.environ:
                config[key] = convert(os.environ[name])
        except ValueError:
            pass
    if config["link_capacity_mbps"] <= 0:
        config["link_capacity_mbps"] = DEFAULTS["link_capacity_mbps"]
    if not 0 <= config["low_threshold"] < config["high_threshold"] <= 100:
        for key in ("low_threshold", "high_threshold"):
            config[key] = DEFAULTS[key]
    return config


def utilization_pct(rate_mbps, capacity_mbps):
    if capacity_mbps <= 0 or rate_mbps is None or rate_mbps < 0:
        return 0.0
    return rate_mbps / capacity_mbps * 100.0


def raw_state(util, low, high):
    if util < low:
        return "LOW"
    if util <= high:
        return "MEDIUM"
    return "HIGH"


class AdaptiveState:
    """Speeds up at once. Slows down one step at a time, and only after traffic has stayed low."""

    def __init__(self, cfg=None, clock=time.monotonic):
        self.cfg = cfg or load_config()
        self.clock = clock
        self.state = "LOW"
        self.since = clock()
        self.transitions = 0

    def interval(self, state=None):
        return int(self.cfg["intervals"][state or self.state])

    def update(self, util):
        """(state, polling interval) for the current link utilisation in percent."""
        target = raw_state(util, self.cfg["low_threshold"], self.cfg["high_threshold"])
        rank, now = STATES.index(self.state), self.clock()
        if STATES.index(target) > rank:
            self._set(target, now)
        elif target != self.state:
            limit = self.cfg["high_threshold" if self.state == "HIGH" else "low_threshold"]
            waited = now - self.since >= self.cfg["min_dwell_seconds"]
            if waited and util < limit - self.cfg["hysteresis_pct"]:
                self._set(STATES[rank - 1], now)
        return self.state, self.interval()

    def _set(self, state, now):
        self.state, self.since = state, now
        self.transitions += 1


def head_status_path():
    return paths.runtime_dir() / "head" / "head_status.json"


def publish(path, **fields):
    try:
        write_json(path, {**fields, "updated_at": time.time()})
        return True
    except OSError:
        return False


def read_published(path, max_age=15.0):
    """What publish() wrote, or None if it is missing, unreadable or too old."""
    data = read_json(path)
    try:
        return data if time.time() - float(data["updated_at"]) <= max_age else None
    except (KeyError, TypeError, ValueError):
        return None


MAX_COMMAND_FLOOR_S = 60
MAX_ESCALATE_IPS = 256


def validate_command(data, now):
    """(polling floor or None, set of IPs to escalate) of a HEAD command.

    Returns None for anything doubtful, and the controller then keeps its own schedule."""
    try:
        if not isinstance(data, dict):
            return None
        expires, issued = float(data["expires_at"]), float(data["issued_at"])
        if not (math.isfinite(expires) and math.isfinite(issued)):
            return None
        if expires <= now or expires <= issued or issued > now + 5:
            return None
        floor = data.get("polling_floor_s")
        if floor is not None:
            if isinstance(floor, bool):
                return None
            floor = float(floor)
            if not (1.0 <= floor <= MAX_COMMAND_FLOOR_S):
                return None
            floor = int(floor)
        ips = data.get("escalate_ips") or []
        if (
            not isinstance(ips, list)
            or len(ips) > MAX_ESCALATE_IPS
            or not all(isinstance(i, str) for i in ips)
        ):
            return None
        return floor, set(ips)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def rate_from_samples(latest, previous):
    """Port rate in Mbit/s from two (timestamp, received bytes, sent bytes) samples.

    Links are full duplex, so this is the busier direction and not the sum of both."""
    dt = latest[0] - previous[0]
    if dt <= 0:
        return 0.0
    received = max(0, latest[1] - previous[1])  # counters restart at zero with the switch
    sent = max(0, latest[2] - previous[2])
    return max(received, sent) * 8 / dt / 1e6
