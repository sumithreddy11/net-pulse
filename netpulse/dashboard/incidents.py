"""The incident board: what is wrong right now, and what changed recently."""

import sqlite3
import threading
import time

from flask import Blueprint, jsonify

from netpulse import paths
from netpulse.core.files import read_json, write_json
from netpulse.core.prediction_reader import read_predictions
from netpulse.dashboard import diagnosis, live

api = Blueprint("incidents", __name__)

MAX_HISTORY = 500
TRAFFIC_ANOMALY_S = 30
SEVERITY = {
    "CRITICAL": ("CRITICAL", "DOWN", "ANOMALY", "UNAVAILABLE"),
    "WARNING": ("WARNING", "WATCH", "ALERT", "STALE", "OFFLINE", "ACTIVE"),
    "HIGH": ("INVALID_DATA",),
}
ORDER = ("CRITICAL", "HIGH", "WARNING", "INFO")
_lock = threading.Lock()  # two open pages must not record the same change twice


def severity_of(state):
    if state.startswith("SENSOR_FAULT_"):
        return "CRITICAL"
    return next((level for level, states in SEVERITY.items() if state in states), "INFO")


class Board:
    """Compares every state with the one seen last time and remembers when it began."""

    def __init__(self, saved, now):
        self.last = dict(saved.get("last", {}))
        self.history = list(saved.get("history", []))
        self.now = now
        self.active = []

    def log(self, category, ident, state, detail, value=None, ts=None):
        self.history.append(
            {
                "ts": ts or self.now,
                "category": category,
                "ident": ident,
                "severity": severity_of(state),
                "state": state,
                "detail": detail,
                "value": value,
            }
        )

    def observe(
        self,
        category,
        ident,
        state,
        problem,
        value=None,
        unit=None,
        since=None,
        detail=None,
        **more,
    ):
        key = f"{category}:{ident}"
        known = self.last.get(key)
        if known is None or known["state"] != state:
            known = self.last[key] = {"state": state, "since": self.now}
            self.log(category, ident, state, detail or f"{ident} -> {state}", value)
        if problem:
            self.active.append(
                {
                    "category": category,
                    "ident": ident,
                    "severity": severity_of(state),
                    "state": state,
                    "value": value,
                    "unit": unit,
                    "detected_at": since or known["since"],
                    "recovery": "ACTIVE",
                    **more,
                }
            )

    def merge(self, events):
        """Add events that the controller recorded itself, each of them once."""
        seen = set(self.last.get("merged", []))
        for ts, *event in events:
            key = f"{ts}:{event[0]}"
            if key not in seen:
                seen.add(key)
                self.log(*event, ts=ts)
        self.last["merged"] = sorted(seen)[-300:]


def observe_sensors(board, arbiter):
    diagnoses, predictions = diagnosis.by_sensor(), read_predictions()
    for ip, sensor in (arbiter.get("measurements") or {}).items():
        name = sensor.get("sensor_id") or ip
        state = sensor.get("measurement_state") or "UNKNOWN"
        value, unit = sensor.get("value"), sensor.get("unit")
        if isinstance(value, float):
            value = round(value, 2)
        investigation = sensor.get("investigation") or {}
        shown = f" ({value} {unit or ''})".replace(" )", ")") if value is not None else ""
        board.observe(
            "measurement",
            name,
            state,
            severity_of(state) != "INFO",
            value,
            unit,
            since=board.now - (investigation.get("duration_s") or 0.0),
            detail=f"{name} measurement -> {state}{shown}",
            diagnosis=diagnoses.get(name),
            investigation=investigation or None,
            escalation_prediction=predictions.get(name),
        )
        contact = sensor.get("communication_state") or "UNKNOWN"
        board.observe(
            "communication",
            name,
            contact,
            contact == "OFFLINE",
            detail=f"{name} communication -> {contact}",
            diagnosis=diagnoses.get(name),
        )


def observe_traffic(board):
    """Sensors that recently sent far more than they normally do."""
    try:
        rows = live.query(
            """
            SELECT sensor_id, MAX(observed_rate_kbps) AS rate FROM flows
            WHERE id > (SELECT MAX(id) FROM flows) - ? AND timestamp >= ?
              AND anomaly = 1 AND rate_sample_valid = 1 GROUP BY sensor_id
            """,
            (live.RECENT_FLOW_ROWS, board.now - TRAFFIC_ANOMALY_S),
        )
    except sqlite3.Error:
        return
    rates = {row["sensor_id"]: round(row["rate"], 1) for row in rows}
    known = {k.split(":", 1)[1] for k in board.last if k.startswith("traffic_anomaly:")}
    for sensor in sorted(known | set(rates)):
        state = "ANOMALY" if sensor in rates else "NORMAL"
        board.observe("traffic_anomaly", sensor, state, sensor in rates, rates.get(sensor), "kbps")


def observe_backup_path(board, backup):
    name, primary = backup.get("backup") or "backup", backup.get("primary") or "primary link"
    state, link = backup.get("state") or "STANDBY", backup.get("link_state") or "UP"
    used = backup.get("primary_util_pct")
    board.observe("backup_path", name, state, state == "ACTIVE", used, "%")
    board.observe(
        "link_failure", primary, link, link == "DOWN", since=backup.get("link_down_since")
    )
    changes = {"ACTIVATE": "ACTIVE", "DEACTIVATE": "STANDBY"}
    board.merge(
        [
            (
                e["ts"],
                "backup_path",
                name,
                changes[e["event"]],
                f"backup path {e['event']}",
                e["util"],
            )
            for e in backup.get("events", [])
        ]
        + [
            (
                e["ts"],
                "link_failure",
                primary,
                e["event"].removeprefix("LINK_"),
                f"{primary}: {e['event']} {e['detail']}".strip(),
            )
            for e in backup.get("link_events", [])
        ]
    )


def build(saved, now):
    board, arbiter = Board(saved, now), live.read_status("arbiter_status.json") or {}
    observe_sensors(board, arbiter)
    observe_traffic(board)
    for name, zone in (arbiter.get("zones") or {}).items():
        level = zone["level"]
        board.observe("zone_risk", name, level, level != "NORMAL", since=zone.get("since"))

    adaptive = live.read_status("adaptive_status.json")
    if adaptive:
        interval = adaptive["polling_interval"]
        board.observe("link", "monitored link", adaptive["state"], False, adaptive["utilization"])
        board.observe("polling", "adaptive interval", f"{interval:g} s", False, interval)
    effective = arbiter.get("effective_polling_s")
    if effective is not None:
        board.observe("polling", "effective interval", f"{effective:g} s", False, effective)

    status, age, fresh = live.read_head()
    state = "FRESH" if fresh else "STALE" if status else "UNAVAILABLE"
    board.observe("head", "HEAD", state, not fresh, age, "s", detail=f"HEAD status -> {state}")

    backup = live.read_status("backup_path_status.json", max_age=30.0)
    if backup:
        observe_backup_path(board, backup)

    def count(category, severity=None):
        return sum(
            entry["category"] == category and severity in (None, entry["severity"])
            for entry in board.active
        )

    board.active.sort(key=lambda entry: ORDER.index(entry["severity"]))
    history = sorted(board.history, key=lambda event: event["ts"])[-MAX_HISTORY:]
    return {"last": board.last, "history": history}, {
        "available": True,
        "updated_at": now,
        "head_fresh": fresh,
        "counters": {
            "active_traffic_anomalies": count("traffic_anomaly"),
            "warning_measurements": count("measurement", "WARNING"),
            "critical_measurements": count("measurement", "CRITICAL"),
            "invalid_measurements": count("measurement", "HIGH"),
            "offline_sensors": count("communication"),
            "link_failures": count("link_failure"),
            "backup_path_active": count("backup_path") > 0,
        },
        "active": board.active,
        "history": history[:-201:-1],
    }


@api.route("/api/incidents")
def incidents():
    path = paths.runtime_dir() / "incident_history.json"
    with _lock:
        saved, result = build(read_json(path) or {}, time.time())
        write_json(path, saved)
    return jsonify(result)
