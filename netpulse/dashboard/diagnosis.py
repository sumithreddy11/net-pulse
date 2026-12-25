"""Turns a sensor's current fault into advice on what to do about it.

The HEAD already stored a general cause with every abnormal reading. The sensor catalog lists the
known problems of each sensor type; this module finds the entry that matches the cause.
"""

import sqlite3

from netpulse import paths
from netpulse.core import prediction_reader
from netpulse.dashboard import layout, live
from netpulse.extender import catalog as sensor_catalog

FAULT_WORDS = {
    "SENSOR_FAULT_STUCK": ["stuck"],
    "SENSOR_FAULT_IMPLAUSIBLE_RATE": ["rate-of-change", "emi", "sudden"],
    "SENSOR_FAULT_CHATTER": ["chatter"],
}
CAUSE_WORDS = {
    "SHARED_SUPPLY_OR_WIRING_FAULT": ["wiring", "shared", "power"],
    "WIRING_EMI_RECURRING": ["emi", "wiring"],
    "CALIBRATION_DRIFT_SUSPECTED": ["calibrat"],
    "CONTACT_WEAR_SUSPECTED": ["chatter", "contact", "wear"],
}
# The catalog only lists faults of the sensor itself, so it has no advice for these.
OTHER_CAUSES = {
    "HARDWARE_OFFLINE_OR_DISCONNECTED",
    "COMMUNICATION_DATA_CORRUPTION",
    "LIMIT_EXCEEDED",
}

LATEST_READINGS = """
    WITH RECURSIVE ids(sensor_id) AS (  -- jumps from sensor to sensor through the index
        SELECT MIN(sensor_id) FROM readings
        UNION ALL
        SELECT (SELECT MIN(sensor_id) FROM readings WHERE sensor_id > ids.sensor_id)
        FROM ids WHERE sensor_id IS NOT NULL
    )
    SELECT r.sensor_id, r.decision, r.cause, r.cause_reason
    FROM ids JOIN readings r ON r.sensor_id = ids.sensor_id
     AND r.receive_epoch = (SELECT MAX(receive_epoch) FROM readings WHERE sensor_id = ids.sensor_id)
"""


def match_known_issue(catalog, sensor_type, fault_code, cause_code):
    """The catalog entry for this fault, or None: no advice is better than wrong advice."""
    words = CAUSE_WORDS.get(cause_code) or FAULT_WORDS.get(fault_code, [])
    for issue in catalog.get(sensor_type, {}).get("known_issues", []):
        if any(word in issue["technique"].lower() for word in words):
            return issue
    return None


def diagnose(catalog, sensor_id, sensor_type, decision, cause_code, cause_reason):
    fault_code = decision if decision.startswith("SENSOR_FAULT_") else None
    issue = None
    if cause_code not in OTHER_CAUSES:
        issue = match_known_issue(catalog, sensor_type, fault_code, cause_code)
    return {
        "sensor_id": sensor_id,
        "sensor_type": sensor_type,
        "fault_code": fault_code,
        "cause_code": cause_code,
        "cause_reason": cause_reason,
        "matched_issue": issue["issue"] if issue else None,
        "recommended_action": issue["technique"] if issue else cause_reason,
        "specific": issue is not None,
    }


def advice(investigation, prediction):
    """Trend and prediction, shown next to the diagnosis. They never change it."""
    trend, prediction = investigation or {}, prediction or {}
    countdown = prediction.get("time_to_critical") or {}
    applicable = not prediction.get("not_applicable")
    return {
        "temporal_classification": trend.get("classification"),
        "temporal_risk_score": trend.get("risk_score"),
        "schedule_priority_rank": trend.get("schedule_priority_rank"),
        "escalation_probability": prediction.get("escalation_probability"),
        "escalation_prediction_age_s": prediction.get("age_s"),
        "escalation_prediction_available": bool(prediction) and applicable,
        "escalation_not_applicable": not applicable,
        "escalation_not_applicable_reason": None if applicable else prediction.get("reason"),
        "confidence_label": prediction.get("confidence_label"),
        "feature_coverage": prediction.get("feature_coverage"),
        "time_to_critical_available": countdown.get("seconds_to_critical") is not None,
        "time_to_critical_s": countdown.get("seconds_to_critical"),
        "time_to_critical_not_applicable_reason": countdown.get("reason"),
        "time_to_critical_horizon_s": countdown.get("horizon_s"),
    }


def by_sensor():
    """{sensor id: diagnosis} for every sensor whose newest reading is not normal."""
    try:
        rows = live.query(LATEST_READINGS, path=paths.head_db())
    except sqlite3.Error:
        return {}
    head_sensors = live.read_head()[0].get("sensors", {})
    predictions = prediction_reader.read_predictions()
    catalog = sensor_catalog.load()
    types = {sensor["id"]: sensor["sensor_type"] for sensor in layout.sensors()}
    result = {}
    for sensor_id, decision, cause, reason in rows:
        if decision == "NORMAL":
            continue
        entry = diagnose(catalog, sensor_id, types.get(sensor_id), decision, cause, reason)
        investigation = head_sensors.get(sensor_id, {}).get("investigation")
        entry["ai"] = advice(investigation, predictions.get(sensor_id))
        result[sensor_id] = entry
    return result
