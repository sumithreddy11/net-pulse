"""Notices when several sensors of one hazard zone start to rise together.

This is an early hint, raised before any of them reaches a limit. It never changes a zone's
level; that takes confirmed CRITICAL readings, see zone_correlation.py. It is a simple count,
not a trained model.
"""

import time

RISING_RISK = 0.3
MIN_MEMBERS = 2
MIN_FRACTION = 0.3  # two rising sensors out of thirty are most likely a coincidence


def is_rising(investigation):
    investigation = investigation or {}
    risk, slope = investigation.get("risk_score") or 0.0, investigation.get("slope") or 0.0
    return risk >= RISING_RISK and slope > 0


class ZoneRiskCorrelator:
    def __init__(self, zones, sensor_by_ip):
        self.members = {
            name: [sensor_by_ip[ip] for ip in zone.get("sensors", []) if ip in sensor_by_ip]
            for name, zone in (zones or {}).items()
        }

    def evaluate(self, investigations, now=None):
        now = now if now is not None else time.time()
        result = {}
        for zone, members in self.members.items():
            rising = [sensor for sensor in members if is_rising(investigations.get(sensor))]
            fraction = len(rising) / len(members) if members else 0.0
            result[zone] = {
                "zone": zone,
                "total_members": len(members),
                "rising_members": rising,
                "rising_count": len(rising),
                "fraction": round(fraction, 3),
                "correlated": len(rising) >= MIN_MEMBERS and fraction >= MIN_FRACTION,
                "checked_at": now,
            }
        return result
