"""Combines the readings of each hazard zone into one level: NORMAL, WATCH, ALERT or CRITICAL.

A zone is CRITICAL only if several of its sensors independently report CRITICAL. Sensor faults
do not count: a broken probe is no evidence of a hazard. A level rises at once and falls one
step per hold period.
"""

import time

LEVELS = ["NORMAL", "WATCH", "ALERT", "CRITICAL"]
HARD_DECISIONS = {"CRITICAL"}
SOFT_DECISIONS = {"WARNING", "UNCONFIRMED_CRITICAL"}


class ZoneCorrelator:
    def __init__(self, zones, hold_s=30.0, clock=time.time):
        self.zones = zones
        self.hold_s = hold_s
        self.clock = clock
        self.state = {}

    def step(self, decisions, now=None):
        """decisions: {sensor IP: decision}. Returns {zone: level and the evidence for it}."""
        now = now if now is not None else self.clock()
        return {
            name: self._step_zone(name, zone, decisions, now) for name, zone in self.zones.items()
        }

    def _step_zone(self, name, zone, decisions, now):
        members = zone.get("sensors", [])
        needed = int(zone.get("critical_count", 2))
        hard = sorted(ip for ip in members if decisions.get(ip) in HARD_DECISIONS)
        soft = sorted(ip for ip in members if decisions.get(ip) in SOFT_DECISIONS)
        if hard:
            evidence = "CRITICAL" if len(hard) >= needed else "ALERT"
        else:
            evidence = "WATCH" if soft else "NORMAL"

        state = self.state.setdefault(name, {"level": "NORMAL", "supported_at": now, "since": now})
        current, target = LEVELS.index(state["level"]), LEVELS.index(evidence)
        if target >= current:
            level, state["supported_at"] = target, now
        elif now - state["supported_at"] >= self.hold_s:
            level, state["supported_at"] = current - 1, now
        else:
            level = current
        if level != current:
            state["level"], state["since"] = LEVELS[level], now
        return {
            "level": state["level"],
            "hard": hard,
            "soft": soft,
            "critical_count": needed,
            "members": members,
            "since": state["since"],
        }

    def uncovered_sensors(self, sensor_ips):
        covered = {ip for zone in self.zones.values() for ip in zone.get("sensors", [])}
        return sorted(set(sensor_ips) - covered)


class CommandWriter:
    """Asks the controller to poll faster while a zone is in trouble. Every command expires, so
    the controller returns to its own schedule if the HEAD stops."""

    def __init__(self, polling_floor, command_ttl_s=10, boot_id=None):
        self.polling_floor = polling_floor  # {level: seconds}
        self.command_ttl_s = command_ttl_s
        self.boot_id = boot_id
        self.seq = 0
        self._last = None

    def build(self, zones, now):
        active = {name: zone for name, zone in zones.items() if zone["level"] != "NORMAL"}
        floors = [
            self.polling_floor[zone["level"]]
            for zone in active.values()
            if zone["level"] in self.polling_floor
        ]
        floor = min(floors, default=None)
        escalate = sorted(
            {
                ip
                for zone in active.values()
                if zone["level"] in ("ALERT", "CRITICAL")
                for ip in zone["members"]
            }
        )
        if (floor, escalate) != self._last:
            self.seq += 1
            self._last = (floor, escalate)
        return {
            "seq": self.seq,
            "boot": self.boot_id,
            "issued_at": now,
            "expires_at": now + self.command_ttl_s,
            "polling_floor_s": floor,
            "escalate_ips": escalate,
            "zones": {name: zone["level"] for name, zone in active.items()},
        }
