"""Details of single sensors, for the Sensors page."""

import json
import time

from flask import Blueprint, jsonify, request

from netpulse import paths
from netpulse.core import arbiter_config, sampling_rate_control
from netpulse.dashboard import diagnosis, layout, live

api = Blueprint("sensors", __name__)

LIMITS = (
    "baseline",
    "warning_value",
    "critical_value",
    "warning_max",
    "critical_max",
    "warning_min",
    "critical_min",
    "allowed_states",
    "warning_states",
    "critical_states",
)


def zones_by_ip():
    result = {}
    for name, zone in arbiter_config.load_config()["zones"].items():
        for ip in zone["sensors"]:
            result.setdefault(ip, []).append(name)
    return result


def sampling_rate(sensor_id):
    """The interval that was asked for, and the one the sensor confirmed."""
    command = sampling_rate_control.read_command(sensor_id)
    acknowledged = sampling_rate_control.read_ack(sensor_id)
    now, baseline = time.time(), sampling_rate_control.BASELINE_INTERVAL_S
    expired = bool(command) and now >= command["expires_at"]
    same = bool(command and acknowledged) and command["version"] == acknowledged["version"]
    return {
        "available": True,
        "baseline_s": baseline,
        "requested_s": command["interval_s"] if command and not expired else baseline,
        "requested_reason": command and command["reason"],
        "requested_expired": expired,
        "achieved_s": acknowledged and acknowledged["effective_interval_s"],
        "achieved_age_s": acknowledged and round(now - acknowledged["applied_at"], 1),
        "achieved_matches_request": same,
    }


@api.route("/api/sensors")
def sensors():
    """One entry for every sensor, healthy ones included."""
    status, head_age, fresh = live.read_head()
    zones, zone_risk = zones_by_ip(), status.get("zone_risk_correlation", {}) if fresh else {}
    diagnoses, result = diagnosis.by_sensor(), []
    for sensor in layout.sensors():
        sensor_id, channel = sensor["id"], sensor.get("channel", {})
        current = status.get("sensors", {}).get(sensor_id, {})
        decision = current.get("latest_decision")
        member_of = zones.get(sensor["ip"], [])
        age = current.get("age_s")
        if age is not None and not fresh:
            age += head_age
        result.append(
            {
                "sensor_id": sensor_id,
                "ip": sensor["ip"],
                "host": sensor["host"],
                "switch": sensor["switch"],
                "sensor_type": sensor["sensor_type"],
                "sensor_class": sensor["sensor_class"],
                "description": sensor["description"],
                "parameter": channel.get("parameter"),
                "unit": channel.get("unit"),
                "channel_type": channel.get("type"),
                "thresholds": {k: channel[k] for k in LIMITS if channel.get(k) is not None},
                "value": current.get("value"),
                # The file of a stopped HEAD stays behind, but it says nothing about now.
                "communication_state": (
                    current.get("communication_state", "OFFLINE") if fresh else "UNKNOWN"
                ),
                "measurement_fault": bool(decision and decision != "NORMAL"),
                "decision": decision,
                "age_s": age and round(age, 1),
                "investigation": current.get("investigation"),
                "zones": member_of,
                "zone_rising": any(
                    sensor_id in zone_risk.get(zone, {}).get("rising_members", ())
                    for zone in member_of
                ),
                "diagnosis": diagnoses.get(sensor_id),
                "sampling": sampling_rate(sensor_id),
            }
        )
    return jsonify(
        available=True,
        head_fresh=fresh,
        head_age_s=head_age,
        sensor_count=len(result),
        sensors=result,
        zones=zone_risk,
    )


@api.route("/api/sensors/history")
def history():
    """The stored readings of one sensor, oldest first."""
    sensor_id = request.args.get("sensor_id")
    if not sensor_id:
        return jsonify(available=False, reason="sensor_id required"), 400
    try:
        limit = max(1, min(int(request.args.get("limit", 300)), 2000))
    except ValueError:
        limit = 300
    if not paths.head_db().exists():
        return jsonify(available=False, reason="The HEAD has not stored any readings yet")
    rows = live.query(
        "SELECT receive_epoch, value_json, decision, scenario FROM readings "
        "WHERE sensor_id = ? ORDER BY receive_epoch DESC LIMIT ?",
        (sensor_id, limit),
        paths.head_db(),
    )
    points, previous = [], None
    for ts, value, decision, scenario in reversed(rows):
        point = {
            "ts": ts,
            "value": json.loads(value) if value else None,
            "decision": decision,
            "scenario": scenario,
        }
        if decision != "NORMAL" and decision != previous:
            point["event"] = "fault_onset"
        elif decision == "NORMAL" and previous not in (None, "NORMAL"):
            point["event"] = "recovery"
        previous = decision
        points.append(point)
    return jsonify(
        available=True,
        sensor_id=sensor_id,
        count=len(points),
        numeric=bool(points) and isinstance(points[-1]["value"], (int, float)),
        points=points,
    )
