"""One searchable log from the files and databases of all programs."""

import csv
import io
import json
import re
import sqlite3
import time
from collections import Counter

from flask import Blueprint, Response, jsonify, request

from netpulse import paths
from netpulse.core import decision_ledger
from netpulse.dashboard import live

api = Blueprint("logs", __name__)

SEVERITIES = ("INFO", "WARNING", "ERROR", "CRITICAL")
MAX_ENTRIES = 4000  # per source
TAIL_BYTES = 2 * 1024 * 1024
LIVE_S = 300
CACHE_S = 3

SECRET = re.compile(
    r"(?i)\b(pass(?:word|wd)?|secret|token|api[_-]?key|authorization|bearer)\b(?:\s*[=:]\s*|\s+)\S+"
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
ERROR = re.compile(r"TRACEBACK|\bERROR\b|\bEXCEPTION\b|\bFAIL(ED|URE)?\b|REJECTED")
WARNING = re.compile(r"\bWARN(ING)?\b|\bSTALE\b")
ACCESS = re.compile(r'\S+ - - \[([^\]]+)\] "(\w+) (\S+) [^"]*" (\d+)')
DECISIONS = {"WARNING": "WARNING", "CRITICAL": "CRITICAL", "INVALID_DATA": "ERROR"}


def entry(ts, severity, event, message, entity=""):
    message = EMAIL.sub("[email]", SECRET.sub(r"\1=[REDACTED]", str(message)))[:400]
    return {
        "ts": ts,
        "severity": severity,
        "event": event,
        "entity": entity or "",
        "message": message,
    }


def severity_of(line):
    line = line.upper()
    if re.search(r"\bCRITICAL\b|\bFATAL\b", line):
        return "CRITICAL"
    if ERROR.search(line):
        return "ERROR"
    return "WARNING" if WARNING.search(line) else "INFO"


def tail(path):
    """The last lines of a file that may be very large."""
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return lines[1:] if size > TAIL_BYTES else lines


def program_log(name, event, interesting):
    lines = tail(paths.runtime_dir() / "logs" / name)
    found = [line for line in lines if re.search(interesting, line)][-MAX_ENTRIES:]
    return [entry(None, severity_of(line), event, line) for line in found]


def controller_events():
    rows = live.query(
        """
        SELECT * FROM events WHERE event_type NOT IN ('PACKET_IN', 'PACKET_OUT')
        ORDER BY id DESC LIMIT ?
        """,
        (MAX_ENTRIES,),
    )
    result = []
    for row in rows:
        message = (
            f"{row['event_type']} s{row['switch_id']} in={row['input_port']} "
            f"out={row['output_port']}"
        )
        if row["anomaly"]:
            message += f" rate={row['observed_rate_kbps']} kbps normal={row['normal_rate_kbps']}"
        problem = row["anomaly"] or row["event_type"] in ("PORT_REMOVED", "LINK_DOWN")
        entity = f"s{row['switch_id']} {row['sensor_id'] or ''}".strip()
        severity = "WARNING" if problem else "INFO"
        result.append(entry(row["timestamp"], severity, row["event_type"], message, entity))
    return result


def controller_actions():
    result = []
    for line in tail(paths.runtime_dir() / "controller_events.jsonl")[-MAX_ENTRIES:]:
        event = json.loads(line)
        severity = "WARNING" if "FAILSAFE" in event["kind"] else "INFO"
        message = f"{event['trigger']} -> {event['action']}"
        result.append(entry(event["ts"], severity, event["kind"], message, event["subject"]))
    return result


def zone_decisions():
    result = []
    for row in decision_ledger.read_recent(limit=1000):
        raised = re.search(r"-> (ALERT|CRITICAL)", row["trigger"] or "")
        message = f"{row['trigger']} -> {row['action']} [{row['outcome'] or 'no outcome yet'}]"
        severity = "WARNING" if raised else "INFO"
        result.append(entry(row["ts"], severity, row["kind"], message, row["subject"]))
    return result


def head_decisions():
    rows = live.query(
        "SELECT receive_epoch, sensor_id, sequence, decision, reason FROM readings "
        "WHERE decision != 'NORMAL' ORDER BY id DESC LIMIT ?",
        (MAX_ENTRIES,),
        paths.head_db(),
    )
    result = [
        entry(
            row["receive_epoch"],
            DECISIONS.get(row["decision"], "WARNING"),
            row["decision"],
            f"seq={row['sequence']} {row['reason'] or ''}",
            row["sensor_id"],
        )
        for row in rows
    ]
    rejected = live.query(
        "SELECT receive_epoch, source_ip, reason FROM rejected_packets ORDER BY id DESC LIMIT 500",
        path=paths.head_db(),
    )
    return result + [
        entry(row["receive_epoch"], "ERROR", "REJECTED_PACKET", row["reason"], row["source_ip"])
        for row in rejected
    ]


def dashboard_log():
    result = []
    for line in tail(paths.runtime_dir() / "logs/dashboard.log"):
        match = ACCESS.match(line)
        if match:
            when, method, url, code = match.groups()
            if url.startswith("/api/") and code < "400":
                continue  # the pages refresh themselves all the time
            ts = time.mktime(time.strptime(when, "%d/%b/%Y %H:%M:%S"))
            severity = "ERROR" if code >= "500" else "WARNING" if code >= "400" else "INFO"
            result.append(entry(ts, severity, f"HTTP_{code}", f"{method} {url} -> {code}"))
        elif severity_of(line) == "ERROR":
            result.append(entry(None, "ERROR", "DASHBOARD_LOG", line))
    return result[-MAX_ENTRIES:]


SOURCES = {
    "controller.events": ("controller", controller_events),
    "controller.actions": ("controller", controller_actions),
    "controller.log": (
        "controller",
        lambda: program_log(
            "controller.log",
            "CONTROLLER_LOG",
            r"ERROR|WARN|Traceback|Exception|onnected|SENSOR MAP|ARBITER|BACKUP",
        ),
    ),
    "zones.decisions": ("arbiter", zone_decisions),
    "head.decisions": ("head", head_decisions),
    "head.log": (
        "head",
        lambda: program_log(
            "head.log", "HEAD_LOG", r"REJECT|ERROR|Traceback|Listening|Registered|hutdown|failed"
        ),
    ),
    "predictions.log": (
        "predictions",
        lambda: program_log("predictions.log", "PREDICTION_LOG", r"\S"),
    ),
    "dashboard.log": ("dashboard", dashboard_log),
}
_cache = {}


def read_source(name):
    """(entries, error text or None)"""
    at, result = _cache.get(name, (0.0, None))
    if time.monotonic() - at < CACHE_S and result is not None:
        return result
    try:
        result = SOURCES[name][1](), None
    except (sqlite3.Error, OSError, ValueError, KeyError) as exc:
        result = [], f"{type(exc).__name__}: {exc}"[:160]
    _cache[name] = (time.monotonic(), result)
    return result


def words(text, change=str):
    return {change(word) for word in (text or "").split(",") if word}


def number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def search(args):
    """(matching entries, state of every source)"""
    wanted, components = words(args.get("source")), words(args.get("component"), str.lower)
    severities, mode = words(args.get("severity"), str.upper), (args.get("mode") or "all").upper()
    text, entity = (args.get(k, "").lower().strip()[:80] for k in ("q", "entity"))
    since, until, now = number(args.get("since")), number(args.get("until")), time.time()
    found, sources = [], []
    for name, (component, _) in SOURCES.items():
        if wanted and name not in wanted:
            continue
        entries, error = read_source(name)
        sources.append(
            {
                "key": name,
                "component": component,
                "count": len(entries),
                "available": error is None,
                "error": error,
            }
        )
        if components and component not in components:
            continue
        for item in entries:
            ts = item["ts"]
            age = "UNDATED" if ts is None else "LIVE" if now - ts <= LIVE_S else "HISTORICAL"
            searched = f"{item['message']} {item['event']} {item['entity']}".lower()
            if (
                (not severities or item["severity"] in severities)
                and mode in ("ALL", age)
                and text in searched
                and entity in item["entity"].lower()
                and (since is None or (ts is not None and ts >= since))
                and (until is None or (ts is not None and ts <= until))
            ):
                found.append({**item, "component": component, "source": name, "mode": age})
    newest_first = args.get("order") != "asc"
    found.sort(key=lambda e: (e["ts"] is None, (e["ts"] or 0) * (-1 if newest_first else 1)))
    return found, sources


@api.route("/api/logs")
def logs():
    try:
        size = max(10, min(200, int(request.args.get("size", 50))))
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        size, page = 50, 1
    found, sources = search(request.args)
    pages = max(1, -(-len(found) // size))
    page = min(page, pages)
    return jsonify(
        total=len(found),
        page=page,
        pages=pages,
        size=size,
        items=found[(page - 1) * size : page * size],
        sources=sources,
        components=sorted({source["component"] for source in sources}),
        severities=SEVERITIES,
        severity_counts=Counter(item["severity"] for item in found),
        max_entries_per_source=MAX_ENTRIES,
    )


@api.route("/api/logs/export")
def export():
    """The filtered log as a CSV file."""
    buffer = io.StringIO()
    table = csv.writer(buffer)
    table.writerow(["time", "severity", "component", "event", "entity", "message"])
    for item in search(request.args)[0]:
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(item["ts"])) if item["ts"] else ""
        cells = [item[key] for key in ("severity", "component", "event", "entity", "message")]
        # A leading = + - or @ would be run as a formula by a spreadsheet program.
        table.writerow([when, *("'" + c if c[:1] in ("=", "+", "-", "@") else c for c in cells)])
    name = f"netpulse_logs_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    return Response(
        buffer.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={name}"},
    )
