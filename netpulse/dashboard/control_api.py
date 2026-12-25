"""What the controller and the HEAD are deciding at the moment."""

import time

from flask import Blueprint, jsonify, request

from netpulse import paths
from netpulse.core import adaptive_core, decision_ledger
from netpulse.core.files import read_json
from netpulse.dashboard import diagnosis, live

api = Blueprint("control", __name__)

METRICS_STALE_S = 30


@api.route("/api/backup_path")
def backup_path():
    status = live.read_status("backup_path_status.json", max_age=30.0)
    return jsonify({**status, "available": True} if status else {"available": False})


@api.route("/api/adaptive")
def adaptive():
    """The controller's own decision; without one, an estimate from the latest port counters."""
    published = live.read_status("adaptive_status.json")
    if published:
        age = time.time() - published["updated_at"]
        return jsonify(**published, source="controller", age_seconds=round(age, 1))

    config = adaptive_core.load_config()
    rates = []
    for port in config["ports"]:
        rows = live.query(
            "SELECT timestamp, rx_bytes, tx_bytes FROM ports "
            "WHERE switch_id = ? AND port = ? ORDER BY id DESC LIMIT 2",
            (config["switch"], port),
        )
        if len(rows) == 2:
            rates.append(adaptive_core.rate_from_samples(tuple(rows[0]), tuple(rows[1])))
    rate = max(rates, default=0.0)
    utilization = adaptive_core.utilization_pct(rate, config["link_capacity_mbps"])
    state = adaptive_core.raw_state(utilization, config["low_threshold"], config["high_threshold"])
    return jsonify(
        switch=config["switch"],
        ports=config["ports"],
        rate_mbps=round(rate, 2),
        capacity_mbps=config["link_capacity_mbps"],
        utilization=round(utilization, 4),
        state=state,
        polling_interval=config["intervals"][state],
        source="dashboard-estimate",
    )


@api.route("/api/ctrl_metrics")
def controller_metrics():
    data = read_json(paths.runtime_dir() / "ctrl_metrics.json")
    if data is None:
        return jsonify(available=False, reason="The controller has not published any metrics yet.")
    age = max(0.0, time.time() - data.get("updated_at", 0))
    if age > METRICS_STALE_S:
        return jsonify(
            available=False, reason="Controller metrics are stale.", stale_age_s=round(age, 1)
        )
    return jsonify(**data, available=True, age_s=round(age, 1))


@api.route("/api/scheduler_stats")
def scheduler_stats():
    status, age, _ = live.read_head()
    if age is None:
        return jsonify({})
    return jsonify(**status.get("scheduler_stats", {}), head_status_age_s=round(age, 3))


@api.route("/api/head")
def head():
    status, age, fresh = live.read_head()
    if not fresh:
        reason = "HEAD status is outdated" if status else "The HEAD has not published a status yet"
        return jsonify(available=False, reason=reason, age_s=age and round(age, 2))
    return jsonify(
        available=True,
        service="HEAD",
        simulation_only=status.get("simulation_only", True),
        updated_epoch=status["updated_epoch"],
        age_s=round(age, 2),
        sensor_count=len(status["sensors"]),
        sensors=status["sensors"],
        decision_counts=status.get("decision_counts", {}),
    )


@api.route("/api/arbiter")
def arbiter():
    status = live.read_status("arbiter_status.json")
    if status is None:
        reason = "The HEAD is not running, so there is no current zone status."
        return jsonify(available=False, reason=reason)
    found = diagnosis.by_sensor()
    for sensor in status["measurements"].values():
        entry = found.get(sensor["sensor_id"], {})
        sensor["context"] = entry.get("matched_issue") or entry.get("cause_reason")
    return jsonify(**status, available=True)


@api.route("/api/decisions")
def decisions():
    try:
        limit = max(1, min(int(request.args.get("limit", 50)), 500))
    except ValueError:
        limit = 50
    kinds = [kind for kind in request.args.get("kind", "").split(",") if kind]
    return jsonify(decisions=decision_ledger.read_recent(limit=limit, kinds=kinds))
