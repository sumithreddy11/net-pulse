"""Follows each sensor over time: is its problem new, lasting, getting worse or coming back?

investigate() runs for every reading, so it only looks at a short window kept in memory.
"""

from collections import deque

TRANSIENT = "TRANSIENT"
PERSISTENT = "PERSISTENT"
ESCALATING = "ESCALATING"
INTERMITTENT = "INTERMITTENT"
RECOVERING = "RECOVERING"
NORMAL = "NORMAL"
INVESTIGATING = "INVESTIGATING"  # too few readings to say more
COMMUNICATION_LOST = "COMMUNICATION_LOST"

FAULT_DECISIONS = {"WARNING", "CRITICAL", "INVALID_DATA", COMMUNICATION_LOST}
BASE_RISK = {
    NORMAL: 0.0,
    RECOVERING: 0.05,
    TRANSIENT: 0.1,
    PERSISTENT: 0.5,
    INTERMITTENT: 0.6,
    ESCALATING: 0.8,
}
MIN_READINGS = 3


def is_fault(decision):
    return decision in FAULT_DECISIONS or str(decision).startswith("SENSOR_FAULT_")


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def slope(points):
    """Change per second of a straight line fitted through (time, value) points."""
    if len(points) < 3:
        return None
    start = points[0][0]
    mean_x = sum(t - start for t, _ in points) / len(points)
    mean_y = sum(v for _, v in points) / len(points)
    spread = sum((t - start - mean_x) ** 2 for t, _ in points)
    if spread < 1e-9:
        return 0.0
    return sum((t - start - mean_x) * (v - mean_y) for t, v in points) / spread


class SensorHistory:
    def __init__(self):
        self.readings = 0
        self.recent = deque(maxlen=40)  # (time, numeric value or None)
        self.fault_since = None
        self.faults = 0  # how many faults began in the current window
        self.window_start = None
        self.category = None
        self.last_packet = None
        self.result = None


class TemporalInvestigator:
    def __init__(
        self,
        recurrence_window_s=120.0,
        min_recurrences_for_intermittent=2,
        persistent_after_s=10.0,
        escalation_slope_eps=0.05,
    ):
        self.recurrence_window_s = recurrence_window_s
        self.min_recurrences = min_recurrences_for_intermittent
        self.persistent_after_s = persistent_after_s
        self.escalation_slope_eps = escalation_slope_eps
        self._sensors = {}

    def investigate(self, sensor_id, ts, decision, value=None, stale=False):
        history = self._sensors.setdefault(sensor_id, SensorHistory())
        if not stale:
            history.last_packet = ts
        history.readings += 1
        history.recent.append((ts, value if is_number(value) else None))

        category_changed = False
        if value is not None and not is_number(value):
            category_changed = history.category not in (None, value)
            history.category = value

        fault, was_fault = is_fault(decision), history.fault_since is not None
        if fault and not was_fault:
            self._fault_begins(history, ts)
        elif not fault:
            history.fault_since = None
        duration = ts - history.fault_since if fault else 0.0
        recurrences = 0
        if history.window_start and ts - history.window_start <= self.recurrence_window_s:
            recurrences = history.faults

        if history.readings < MIN_READINGS:
            kind, trend, risk = INVESTIGATING, None, 0.2
        else:
            trend = slope([(t, v) for t, v in history.recent if v is not None][-10:])
            kind = self._classify(fault, was_fault, duration, recurrences, trend, category_changed)
            risk = BASE_RISK[kind] + min(0.3, duration / 120.0) + min(0.2, abs(trend or 0.0) * 2)
        history.result = {
            "sensor_id": sensor_id,
            "classification": kind,
            "risk_score": round(min(1.0, risk), 3),
            "duration_s": round(duration, 2),
            "recurrence_count": recurrences,
            "slope": round(trend, 4) if trend is not None else None,
            "is_fault": fault,
            "categorical_transitioned": category_changed,
            "stale": stale,
        }
        return history.result

    def _fault_begins(self, history, ts):
        history.fault_since = ts
        start = history.window_start
        if start is None or ts - start > self.recurrence_window_s:
            history.window_start, history.faults = ts, 0
        history.faults += 1

    def _classify(self, fault, was_fault, duration, recurrences, trend, category_changed):
        if not fault:
            if was_fault:
                return RECOVERING
            return INTERMITTENT if category_changed else NORMAL
        if recurrences >= self.min_recurrences:
            return INTERMITTENT
        if trend is not None and abs(trend) >= self.escalation_slope_eps:
            return ESCALATING
        return PERSISTENT if duration >= self.persistent_after_s else TRANSIENT

    def refresh_stale(self, now, offline_after_s, sensor_ids):
        """Current results of all sensors. One that went silent counts as a fault, instead of
        keeping the state it had when its last packet arrived."""
        results = {}
        for sensor_id in sensor_ids:
            history = self._sensors.get(sensor_id)
            if history is None or history.last_packet is None:
                continue
            if now - history.last_packet >= offline_after_s:
                self.investigate(sensor_id, now, COMMUNICATION_LOST, stale=True)
            results[sensor_id] = history.result
        return results
