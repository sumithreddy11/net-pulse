"""History of automatic decisions: what triggered them, what was done and what came of it.

Kept in decisions.db, apart from the measurements. A problem with this file must never stop the
HEAD, so writing never raises: entries wait in memory and are retried, and a damaged file is
renamed and replaced by a new one.
"""

import collections
import json
import math
import os
import sqlite3
import time
from pathlib import Path

from netpulse import paths

COLUMNS = (
    "ts",
    "kind",
    "subject",
    "trigger",
    "inputs",
    "action",
    "expected_outcome",
    "outcome",
    "outcome_ts",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT,
    trigger TEXT,
    inputs TEXT,
    action TEXT,
    expected_outcome TEXT,
    outcome TEXT,
    outcome_ts REAL
);
CREATE INDEX IF NOT EXISTS idx_decisions_kind_ts ON decisions(kind, ts);
"""


def default_path():
    return paths.runtime_dir() / "decisions.db"


def is_valid(entry):
    if not isinstance(entry, dict) or not entry.get("kind"):
        return False
    ts = entry.get("ts")
    is_number = isinstance(ts, (int, float)) and not isinstance(ts, bool)
    return isinstance(entry["kind"], str) and is_number and math.isfinite(ts)


class Ledger:
    def __init__(self, path=None, max_rows=50000, max_pending=1000):
        self.path = str(path or default_path())
        self.max_rows = max_rows
        self.pending = collections.deque(maxlen=max_pending)
        self.dropped = 0
        self.last_error = None
        self.quarantined = None
        self.conn = None
        self._open()

    @property
    def healthy(self):
        return self.conn is not None and self.last_error is None

    def _open(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            try:
                self.conn = self._connect()
            except sqlite3.OperationalError:
                raise
            except sqlite3.DatabaseError:
                self._quarantine()
                self.conn = self._connect()
            self.last_error = None
        except (OSError, sqlite3.Error) as exc:
            self.conn, self.last_error = None, f"ledger open failed: {exc}"

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=5.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            conn.execute(
                "DELETE FROM decisions WHERE id <= (SELECT MAX(id) FROM decisions) - ?",
                (self.max_rows,),
            )
            conn.commit()
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def _quarantine(self):
        self.quarantined = f"{self.path}.corrupt-{int(time.time())}"
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.path + suffix):
                os.replace(self.path + suffix, self.quarantined + suffix)

    def _insert(self, entry):
        values = {**entry, "inputs": json.dumps(entry.get("inputs") or {}, default=str)}
        marks = ",".join("?" * len(COLUMNS))
        cursor = self.conn.execute(
            f"INSERT INTO decisions({','.join(COLUMNS)}) VALUES({marks})",
            [values.get(column) for column in COLUMNS],
        )
        self.conn.commit()
        return cursor.lastrowid

    def add(self, entry):
        """The row id, or None if the entry is invalid or has to wait for a retry."""
        if not is_valid(entry):
            self.dropped += 1
            return None
        if self.conn is None:
            self._open()
        try:
            if self.conn is None:
                raise sqlite3.OperationalError(self.last_error)
            while self.pending:
                self._insert(self.pending[0])
                self.pending.popleft()
            row = self._insert(entry)
            self.last_error = None
            return row
        except (sqlite3.Error, TypeError, ValueError) as exc:
            self.last_error = f"ledger write failed: {exc}"
            if not isinstance(exc, sqlite3.OperationalError):
                self.close()
            self.dropped += len(self.pending) == self.pending.maxlen
            self.pending.append(entry)
            return None

    def set_outcome(self, row, outcome, ts=None):
        if self.conn is None or row is None:
            return False
        try:
            self.conn.execute(
                "UPDATE decisions SET outcome=?, outcome_ts=? WHERE id=?",
                (outcome, ts or time.time(), row),
            )
            self.conn.commit()
            return True
        except sqlite3.Error as exc:
            self.last_error = f"ledger update failed: {exc}"
            return False

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None


def read_recent(path=None, limit=100, kinds=None, since=None):
    """The newest entries, newest first; [] if there is no ledger yet."""
    path = Path(path or default_path())
    if not path.exists():
        return []
    conditions, values = ["1=1"], []
    if since is not None:
        conditions.append("ts >= ?")
        values.append(since)
    if kinds:
        conditions.append(f"kind IN ({','.join('?' * len(kinds))})")
        values += kinds
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3.0)
    try:
        rows = conn.execute(
            f"SELECT id,{','.join(COLUMNS)} FROM decisions "
            f"WHERE {' AND '.join(conditions)} ORDER BY id DESC LIMIT ?",
            [*values, max(1, min(int(limit), 1000))],
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    entries = [dict(zip(("id", *COLUMNS), row)) for row in rows]
    for entry in entries:
        entry["inputs"] = json.loads(entry["inputs"] or "{}")
    return entries
