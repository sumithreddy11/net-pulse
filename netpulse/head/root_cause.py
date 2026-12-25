"""Turns a detected fault into its most likely cause and a hint about what to check first.

Fixed rules, so every answer can be traced back to the evidence behind it. If the evidence fits
no rule, the cause stays UNKNOWN_DEGRADATION.
"""

import time
from collections import deque

CAUSES = {
    "HARDWARE_OFFLINE_OR_DISCONNECTED": "The sensor stopped communicating. Check its power and "
    "cable first.",
    "COMMUNICATION_DATA_CORRUPTION": "Packets arrive malformed, duplicated or out of order. Check "
    "the network path and the sensor's transmitter, not the measured value.",
    "SHARED_SUPPLY_OR_WIRING_FAULT": "Both probes of this sensor failed at the same time. A shared "
    "power supply or connector is more likely than two separate failures.",
    "PROBE_BLOCKED_OR_DEAD": "The probe always reports the same value. It may be blocked, fouled "
    "or disconnected.",
    "WIRING_EMI_RECURRING": "Impossible jumps keep coming back. This fits electrical interference "
    "or a loose connection.",
    "TRANSIENT_GLITCH_ONE_OFF": "One impossible jump that was not repeated. Keep watching; do not "
    "act on a single sample.",
    "CONTACT_WEAR_SUSPECTED": "The state changes faster than the equipment can. This is typical of "
    "a worn or dirty switch contact.",
    "CALIBRATION_DRIFT_SUSPECTED": "The two probes disagree although neither looks faulty. One of "
    "them has probably drifted out of calibration.",
    "LIMIT_EXCEEDED": "The sensor itself shows no sign of a fault. Treat the reading as real and "
    "check the site.",
    "UNKNOWN_DEGRADATION": "The evidence fits no known pattern. Inspect the sensor manually.",
}
STUCK = "SENSOR_FAULT_STUCK"
RECURRING = 3


class RecurrenceTracker:
    """Counts how often a fault happened recently."""

    def __init__(self, window_s=120.0, maxlen=64):
        self.window_s, self.maxlen = window_s, maxlen
        self._events = {}

    def record_and_count(self, key, now):
        events = self._events.setdefault(key, deque(maxlen=self.maxlen))
        events.append(now)
        while now - events[0] > self.window_s:
            events.popleft()
        return len(events)


def classify(
    *,
    recurrence,
    sensor_id,
    decision=None,
    channel=None,
    fault=None,
    pair_fault=None,
    dual_check=None,
    validation_status=None,
    now=None,
):
    """(cause, explanation). `fault` and `pair_fault` are SENSOR_FAULT_* codes or None."""
    now = now if now is not None else time.time()
    if validation_status == "REJECTED":
        cause = "COMMUNICATION_DATA_CORRUPTION"
    elif fault == STUCK:
        shared = pair_fault == STUCK
        cause = "SHARED_SUPPLY_OR_WIRING_FAULT" if shared else "PROBE_BLOCKED_OR_DEAD"
    elif fault == "SENSOR_FAULT_IMPLAUSIBLE_RATE":
        count = recurrence.record_and_count((sensor_id, channel, fault), now)
        cause = "WIRING_EMI_RECURRING" if count >= RECURRING else "TRANSIENT_GLITCH_ONE_OFF"
    elif fault == "SENSOR_FAULT_CHATTER":
        cause = "CONTACT_WEAR_SUSPECTED"
    elif not pair_fault and any(
        not check["corroborated"] for check in (dual_check or {}).get("confirmations", ())
    ):
        cause = "CALIBRATION_DRIFT_SUSPECTED"
    elif decision in ("WARNING", "CRITICAL"):
        cause = "LIMIT_EXCEEDED"
    else:
        cause = "UNKNOWN_DEGRADATION"
    return cause, CAUSES[cause]
