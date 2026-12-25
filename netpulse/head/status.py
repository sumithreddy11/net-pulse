"""Builds the HEAD's status files, which the dashboard and the controller read."""

import json
import time

from netpulse.head.storage import VALID_DECISIONS


def sensor_status(latest, valid, offline_after_s, now, investigation=None, rank=None):
    """State of one sensor from its newest reading and its newest valid reading."""
    if latest is None:
        return {
            "state": "OFFLINE",
            "communication_state": "OFFLINE",
            "measurement_state": "NO_VALID_READING",
            "latest_decision": None,
            "age_s": None,
            "last_seen_age_s": None,
            "last_valid_age_s": None,
        }

    seen_age = max(0.0, now - latest[0])
    online = seen_age <= offline_after_s
    state, state_age, fresh = "NO_VALID_READING", None, False
    parameter = value = unit = None
    if valid is not None:
        state_age = max(0.0, now - valid[0])
        fresh = state_age <= offline_after_s
        state, parameter, value, unit = valid[1], valid[2], json.loads(valid[3]), valid[4]
    if online and latest[1] not in VALID_DECISIONS:
        # A current fault must not hide behind the last good value.
        state, state_age, fresh = latest[1], seen_age, True

    if investigation is not None and rank is not None:
        investigation = {**investigation, "schedule_priority_rank": rank}
    return {
        "state": state if fresh else "OFFLINE",
        "communication_state": "ONLINE" if online else "OFFLINE",
        "measurement_state": state,
        "measurement_fresh": fresh,
        "latest_decision": latest[1],
        "age_s": round(seen_age, 3),
        "last_seen_age_s": round(seen_age, 3),
        "last_valid_age_s": round(state_age, 3) if state_age is not None else None,
        "parameter": parameter,
        "value": value,
        "unit": unit,
        "investigation": investigation,
    }


def arbiter_status(sensors, profiles, zones, command, controller_interval):
    """The combined view behind the dashboard's Hazard zones page."""
    now = time.time()
    measurements = {}
    for sensor_id, sensor in sensors.items():
        ip = profiles[sensor_id].get("ip")
        measurements[ip] = {
            "sensor_id": sensor_id,
            "measurement_state": sensor["measurement_state"],
            "communication_state": sensor["communication_state"],
            "value": sensor.get("value"),
            "unit": sensor.get("unit"),
            "investigation": sensor.get("investigation"),
        }
    floor = command.get("polling_floor_s")
    intervals = [interval for interval in (controller_interval, floor) if interval]
    return {
        "updated_epoch": now,
        "updated_at": now,
        "zones": zones,
        "measurements": measurements,
        "command": command,
        "effective_polling_s": min(intervals, default=None),
    }
