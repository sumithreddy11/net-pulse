"""The HEAD's SQLite database.

Rows are committed in batches: one commit per packet cannot keep up with 100 sensors.
"""

import sqlite3
import time
from pathlib import Path

VALID_DECISIONS = ("NORMAL", "WARNING", "CRITICAL")
COMMIT_ROWS = 50
COMMIT_INTERVAL_S = 0.5

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receive_epoch REAL NOT NULL,
    send_epoch REAL,
    tx_monotonic_ns INTEGER,
    rx_monotonic_ns INTEGER,
    source_ip TEXT NOT NULL,
    sensor_id TEXT,
    run_id TEXT,
    sequence INTEGER,
    parameter TEXT,
    value_json TEXT,
    unit TEXT,
    scenario TEXT,
    channel TEXT,
    decision TEXT NOT NULL,
    validation_status TEXT NOT NULL,
    reason TEXT,
    cause TEXT,
    cause_reason TEXT,
    udp_payload_bytes INTEGER,
    payload_sha256 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_readings_sensor ON readings(sensor_id, id);
CREATE INDEX IF NOT EXISTS idx_readings_sensor_time ON readings(sensor_id, receive_epoch);
CREATE INDEX IF NOT EXISTS idx_readings_run ON readings(sensor_id, run_id, sequence);
CREATE INDEX IF NOT EXISTS idx_readings_status ON readings(sensor_id, validation_status, id);
CREATE TABLE IF NOT EXISTS rejected_packets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receive_epoch REAL NOT NULL,
    source_ip TEXT NOT NULL,
    reason TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS security_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receive_epoch REAL NOT NULL,
    source_ip TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail TEXT
);
"""


class Storage:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.pending = 0
        self.last_commit = time.monotonic()

    def _insert(self, table, row):
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        self.db.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(row.values()))
        self.pending += 1

    def add_reading(self, **row):
        self._insert("readings", row)

    def add_rejected(self, now, source_ip, reason, digest):
        self._insert(
            "rejected_packets",
            {
                "receive_epoch": now,
                "source_ip": source_ip,
                "reason": reason,
                "payload_sha256": digest,
            },
        )

    def add_security_event(self, now, source_ip, event_type, detail):
        self._insert(
            "security_events",
            {
                "receive_epoch": now,
                "source_ip": source_ip,
                "event_type": event_type,
                "detail": detail,
            },
        )

    def is_duplicate(self, sensor_id, run_id, sequence):
        return (
            self.db.execute(
                "SELECT 1 FROM readings WHERE sensor_id=? AND run_id=? AND sequence=? LIMIT 1",
                (sensor_id, run_id, sequence),
            ).fetchone()
            is not None
        )

    def last_sequence(self, sensor_id, run_id):
        return self.db.execute(
            "SELECT MAX(sequence) FROM readings WHERE sensor_id=? AND run_id=? "
            "AND validation_status='ACCEPTED'",
            (sensor_id, run_id),
        ).fetchone()[0]

    def latest(self, sensor_id):
        """(newest accepted reading, newest valid one), as kept in the status cache."""
        newest = (
            "SELECT receive_epoch, decision, parameter, value_json, unit FROM readings "
            "WHERE sensor_id=? AND validation_status='ACCEPTED' {} ORDER BY id DESC LIMIT 1"
        )
        accepted = self.db.execute(newest.format(""), (sensor_id,)).fetchone()
        valid = self.db.execute(
            newest.format(f"AND decision IN {VALID_DECISIONS}"), (sensor_id,)
        ).fetchone()
        return accepted, valid

    def decision_counts(self):
        return dict(self.db.execute("SELECT decision, COUNT(*) FROM readings GROUP BY decision"))

    def commit(self, force=False):
        now = time.monotonic()
        due = self.pending >= COMMIT_ROWS or now - self.last_commit >= COMMIT_INTERVAL_S
        if self.pending and (force or due):
            self.db.commit()
            self.pending = 0
            self.last_commit = now

    def close(self):
        self.db.close()
