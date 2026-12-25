"""Reads the state of the running network. Nothing in here changes anything."""

import sqlite3
import time

from netpulse import paths
from netpulse.core.files import read_json
from netpulse.network import profiles

PORT_STALE_S = 15
HEAD_STALE_S = 10
LOCAL_PORT = 4294967294  # OpenFlow's number for the switch itself

# The tables grow by millions of rows, so pages only look at the newest ones.
RECENT_PORT_ROWS = 2000
RECENT_FLOW_ROWS = 60000
RECENT_EVENT_ROWS = 100000


def open_database(path):
    """A read-only connection that never delays the controller or the HEAD."""
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def query(sql, values=(), path=None):
    conn = open_database(path or paths.telemetry_db())
    try:
        return conn.execute(sql, values).fetchall()
    finally:
        conn.close()


def read_status(name, max_age=15.0):
    """A status file of the controller or the HEAD, or None if it is missing or outdated."""
    data = read_json(paths.runtime_dir() / name)
    try:
        return data if time.time() - float(data["updated_at"]) <= max_age else None
    except (KeyError, TypeError, ValueError):
        return None


def read_head():
    """(status, age in seconds, whether it is current); ({}, None, False) if there is none."""
    status = read_json(paths.runtime_dir() / "head" / "head_status.json")
    try:
        if not isinstance(status["sensors"], dict):
            raise TypeError("sensors")
        age = max(0.0, time.time() - float(status["updated_epoch"]))
    except (KeyError, TypeError, ValueError):
        return {}, None, False
    return status, age, age <= HEAD_STALE_S


def controller_listening():
    """Looks at the list of open ports: connecting would disturb the controller."""
    port = f":{profiles.current().controller_port:04X}"
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table, encoding="utf-8") as rows:
                if any(f[1].endswith(port) and f[3] == "0A" for f in map(str.split, rows)):
                    return True
        except OSError:
            continue
    return False


def active_switches():
    """Datapath ids of the switches that delivered statistics recently."""
    rows = query(
        """
        SELECT DISTINCT switch_id FROM ports
        WHERE switch_id IS NOT NULL AND port != ? AND timestamp >= ?
          AND id > (SELECT MAX(id) FROM ports) - ?
        ORDER BY switch_id
        """,
        (LOCAL_PORT, time.time() - PORT_STALE_S, RECENT_PORT_ROWS),
    )
    return [int(row["switch_id"]) for row in rows]


def number_switches_from_one(value):
    """The pages call the switches s1, s2, ... on every network; the tables hold datapath ids."""
    base = profiles.current().dpid_base - 1
    if isinstance(value, list):
        return [number_switches_from_one(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {key: number_switches_from_one(item) for key, item in value.items()}
    for key in ("switch", "switch_id"):
        if type(out.get(key)) is int and out[key] > base:
            out[key] -= base
    if isinstance(out.get("connected_switch_ids"), list):
        out["connected_switch_ids"] = [
            i - base if i > base else i for i in out["connected_switch_ids"]
        ]
    return out
