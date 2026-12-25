"""Traffic, flow rules, events and the shape of the network."""

import time

from flask import Blueprint, jsonify, request

from netpulse import paths
from netpulse.dashboard import layout, live
from netpulse.network import profiles

api = Blueprint("network", __name__)

SUMMARY_CACHE_S = 30
PACKET_RATE_WINDOW_S = 30
ANOMALY_FRESH_S = 60
INCIDENT_GAP_S = 30

FLOW_COLUMNS = "switch_id, priority, input_port, source_mac, destination_mac, output_port"
FORWARDING_RULES = """
    priority >= 100
    AND source_mac IS NOT NULL AND source_mac != ''
    AND destination_mac IS NOT NULL AND destination_mac != ''
    AND output_port IS NOT NULL
    AND id > (SELECT COALESCE(MAX(id), 0) FROM flows) - ?
"""

_summary = {"at": 0.0, "counts": None}


@api.route("/api/network")
def network():
    head_fresh = live.read_head()[2]
    checks = {
        "controller_listening": live.controller_listening(),
        "head_fresh": head_fresh,
        "database": paths.telemetry_db().exists(),
    }
    current, sensors = profiles.current(), len(layout.sensors())
    return jsonify(
        name=current.name,
        label=f"{sensors} sensors",
        sensors=sensors,
        controller_port=current.controller_port,
        verified=all(checks.values()),
        checks=checks,
    )


@api.route("/api/topology")
def topology():
    try:
        return jsonify(layout.build())
    except (OSError, ValueError, KeyError) as exc:
        return jsonify(error=f"The topology description is not usable: {exc}"), 503


@api.route("/api/status")
def status():
    listening = live.controller_listening()
    try:
        switches, database = live.active_switches(), True
    except live.sqlite3.Error:
        switches, database = [], False
    expected = len(layout.build()["switches"])
    state = "OFFLINE"
    if listening:
        state = "ONLINE" if database and len(switches) >= expected else "DEGRADED"
    return jsonify(
        network_status=state,
        controller_listener=listening,
        connected_switches=len(switches),
        connected_switch_ids=switches,
        expected_switches=expected,
        database_available=database,
        telemetry_stale_after_seconds=live.PORT_STALE_S,
    )


def _summary_counts():
    flows = live.query(
        f"SELECT COUNT(*) FROM (SELECT DISTINCT {FLOW_COLUMNS} FROM flows WHERE {FORWARDING_RULES})",
        (live.RECENT_FLOW_ROWS,),
    )[0][0]
    # The totals stop growing at the row limit, so the page needs the rate as a separate value.
    packets_in, packets_out, recent = live.query(
        """
        SELECT SUM(event_type = 'PACKET_IN'), SUM(event_type = 'PACKET_OUT'),
               SUM(event_type = 'PACKET_IN' AND timestamp >= ?)
        FROM events WHERE id > (SELECT COALESCE(MAX(id), 0) FROM events) - ?
        """,
        (time.time() - PACKET_RATE_WINDOW_S, live.RECENT_EVENT_ROWS),
    )[0]
    return {
        "switches": len(live.active_switches()),
        "flows": flows,
        "packet_ins": packets_in or 0,
        "packet_outs": packets_out or 0,
        "packet_in_rate": round((recent or 0) / PACKET_RATE_WINDOW_S, 2),
    }


@api.route("/api/summary")
def summary():
    if _summary["counts"] is None or time.time() - _summary["at"] >= SUMMARY_CACHE_S:
        try:
            _summary.update(at=time.time(), counts=_summary_counts())
        except live.sqlite3.Error:
            if _summary["counts"] is None:
                raise
    macs = live.read_status("mac_status.json") or {}
    return jsonify(**_summary["counts"], learned_macs=macs.get("learned_macs", 0))


@api.route("/api/events")
def events():
    rows = live.query(
        """
        SELECT id, timestamp, event_type, switch_id, source_mac AS src_mac,
               destination_mac AS dst_mac, input_port, output_port, priority, sensor_ip,
               sensor_id, sensor_type, sensor_class, slice_name, normal_rate_kbps,
               observed_rate_kbps, anomaly
        FROM events WHERE ? OR event_type NOT IN ('PACKET_IN', 'PACKET_OUT')
        ORDER BY id DESC LIMIT 100
        """,
        (request.args.get("include_packet") == "1",),
    )
    return jsonify([dict(row) for row in rows])


@api.route("/api/flows/latest")
def latest_flows():
    rows = live.query(
        f"""
        SELECT id, switch_id AS switch, priority, input_port AS in_port, source_mac AS src_mac,
               destination_mac AS dst_mac, output_port AS out_port, packets, bytes, duration
        FROM flows WHERE id IN (
            SELECT MAX(id) FROM flows WHERE {FORWARDING_RULES} GROUP BY {FLOW_COLUMNS}
        )
        ORDER BY switch_id, input_port, output_port
        """,
        (live.RECENT_FLOW_ROWS,),
    )
    return jsonify([dict(row) for row in rows])


@api.route("/api/anomalies")
def anomalies():
    newest = live.query("SELECT COALESCE(MAX(id), 0) FROM flows")[0][0]
    oldest = max(0, newest - live.RECENT_EVENT_ROWS)
    where = "id > ? AND id <= ? AND anomaly = 1 AND rate_sample_valid = 1"
    window = (oldest, newest)
    totals = live.query(
        f"""
        SELECT COUNT(*) AS detections, COUNT(DISTINCT sensor_ip) AS affected_sensors,
               COUNT(DISTINCT switch_id) AS affected_switches,
               COALESCE(SUM(priority >= 200), 0) AS escalated_samples,
               MAX(timestamp) AS latest_anomaly_timestamp
        FROM flows WHERE {where}
        """,
        window,
    )[0]
    # Samples of one sensor belong together until nothing was detected for INCIDENT_GAP_S.
    incidents = live.query(
        f"""
        WITH ordered AS (
            SELECT timestamp, LAG(timestamp) OVER (
                PARTITION BY sensor_ip, source_mac, destination_mac, input_port
                ORDER BY timestamp, id
            ) AS previous
            FROM flows WHERE {where}
        )
        SELECT COALESCE(SUM(previous IS NULL OR timestamp - previous > ?), 0) FROM ordered
        """,
        (*window, INCIDENT_GAP_S),
    )[0][0]
    rows = live.query(
        f"""
        SELECT id, timestamp, switch_id, sensor_ip, sensor_id, sensor_type, sensor_class,
               slice_name, normal_rate_kbps, observed_rate_kbps, priority,
               observed_rate_kbps / NULLIF(normal_rate_kbps, 0) AS rate_multiplier
        FROM flows WHERE {where} ORDER BY id DESC LIMIT 50
        """,
        window,
    )
    latest = totals["latest_anomaly_timestamp"]
    age = max(0.0, time.time() - latest) if latest is not None else None
    freshness = "NO_DATA"
    if age is not None:
        freshness = "FRESH" if age <= ANOMALY_FRESH_S else "STALE"
    return jsonify(
        window={"lookback_rows": live.RECENT_EVENT_ROWS},
        summary={
            **dict(totals),
            "sample_count": totals["detections"],
            "inferred_incidents_30s": incidents,
            "latest_anomaly_age_s": round(age, 1) if age is not None else None,
            "freshness": freshness,
            "freshness_threshold_s": ANOMALY_FRESH_S,
        },
        detections=[dict(row) for row in rows],
    )


def port_rate(samples, now):
    """Current rates in bit/s from the newest two samples of a port, and how good they are."""
    latest, previous = samples[0], samples[1] if len(samples) > 1 else None
    if now - (latest["timestamp"] or 0) > live.PORT_STALE_S:
        return 0.0, 0.0, "STALE"
    if previous is None:
        return 0.0, 0.0, "BASELINE"
    elapsed = latest["timestamp"] - previous["timestamp"]
    received = (latest["rx_bytes"] or 0) - (previous["rx_bytes"] or 0)
    sent = (latest["tx_bytes"] or 0) - (previous["tx_bytes"] or 0)
    if elapsed <= 0:
        return 0.0, 0.0, "INVALID_INTERVAL"
    if received < 0 or sent < 0:
        return 0.0, 0.0, "RESET_REJECTED"
    return received * 8 / elapsed, sent * 8 / elapsed, "VALID"


@api.route("/api/metrics")
def metrics():
    rows = live.query(
        """
        SELECT * FROM (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY switch_id, port ORDER BY id DESC) AS number
            FROM ports WHERE port != ? AND id > (SELECT MAX(id) FROM ports) - ?
        )
        WHERE number <= 2 ORDER BY switch_id, port, number
        """,
        (live.LOCAL_PORT, live.RECENT_PORT_ROWS),
    )
    samples = {}
    for row in rows:
        samples.setdefault((row["switch_id"], row["port"]), []).append(dict(row))

    counters = ("rx_packets", "tx_packets", "rx_bytes", "tx_bytes", "rx_drops", "tx_drops")
    totals, now = dict.fromkeys(counters, 0), time.time()
    ports, rx_total, tx_total = [], 0.0, 0.0
    for (switch, port), port_samples in samples.items():
        rx, tx, quality = port_rate(port_samples, now)
        rx_total, tx_total = rx_total + rx, tx_total + tx
        values = {name: port_samples[0][name] or 0 for name in counters}
        for name, value in values.items():
            totals[name] += value
        ports.append(
            {
                "switch": switch,
                "port": port,
                **values,
                "rx_rate": round(rx / 1000, 2),
                "tx_rate": round(tx / 1000, 2),
                "counter_reset": quality == "RESET_REJECTED",
                "rate_sample_valid": quality == "VALID",
                "rate_status": quality,
            }
        )
    drops = totals.pop("rx_drops") + totals.pop("tx_drops")
    return jsonify(
        ports=ports,
        fresh=any(port["rate_status"] != "STALE" for port in ports),
        max_port_rate_kbps=max((port["rx_rate"] + port["tx_rate"] for port in ports), default=0.0),
        totals={
            **totals,
            "drops": drops,
            "rx_rate_kbps": round(rx_total / 1000, 2),
            "tx_rate_kbps": round(tx_total / 1000, 2),
        },
    )
