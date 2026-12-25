"""Writes events and flow history to SQLite without blocking the controller.

The event loop only puts rows into a queue; two writers store them in batches.
"""

import sqlite3
import time
from pathlib import Path
from queue import Empty

from ryu.lib import hub

try:
    from eventlet import tpool as _tpool  # real threads for blocking calls
except ImportError:
    _tpool = None

# A switch reports 2**64-1 for a counter it does not support. SQLite integers are signed
# 64-bit, so such values are stored as NULL.
OFP_UINT64_MAX = 2**64 - 1
SQLITE_INTEGER_MAX = 2**63 - 1
SCHEMA = Path(__file__).with_name("schema.sql")


def _sqlite_safe_counter(value):
    if value is None or value == OFP_UINT64_MAX or value > SQLITE_INTEGER_MAX or value < 0:
        return None
    return value


def _run_blocking(fn, *args):
    """Run a blocking call off the Ryu event loop when tpool is available."""
    if _tpool is not None:
        return _tpool.execute(fn, *args)
    return fn(*args)


class Database:
    def _db_connect(self, timeout):
        """Open a SQLite connection with an explicit, bounded lock wait."""
        conn = sqlite3.connect(self.db_path, timeout=timeout)
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        if self._db_wal:
            conn.execute("PRAGMA synchronous = NORMAL")  # safe in WAL mode
        return conn

    def _enable_wal(self, conn):
        """WAL lets dashboard readers run without blocking controller writes."""
        self._db_wal = False
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            self._db_wal = str(mode).lower() == "wal"
            print(f"[DATABASE] journal_mode={mode}")
        except Exception as exc:
            print(
                "[DATABASE] Could not enable WAL "
                f"({type(exc).__name__}: {exc}); stop the dashboard "
                "and restart the controller."
            )

    def _init_database(self):
        conn = self._db_connect(10.0)
        self._enable_wal(conn)
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        conn.commit()
        conn.close()
        print("[DATABASE] SQLite database initialized")

    def _write_batch(self, insert_sql, batch):
        """Blocking batch insert; runs in an OS thread via _run_blocking."""
        conn = self._db_connect(10.0)
        try:
            conn.executemany(insert_sql, batch)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _log_event(
        self,
        event_type,
        switch_id,
        source_mac=None,
        destination_mac=None,
        input_port=None,
        output_port=None,
        priority=None,
        sensor_ip=None,
        sensor_metadata=None,
        observed_rate_kbps=None,
        anomaly=0,
    ):
        """
        Enqueue an event for batched persistence.

        Queue.put applies backpressure when the bounded queue is full;
        events are not silently dropped.
        """

        if sensor_metadata is None:
            sensor_metadata = {
                "sensor_id": None,
                "sensor_type": "UNKNOWN",
                "sensor_class": "UNKNOWN",
                "slice": "UNKNOWN",
                "normal_rate_kbps": 0.0,
            }

        row = (
            time.time(),
            event_type,
            switch_id,
            source_mac,
            destination_mac,
            input_port,
            output_port,
            priority,
            sensor_ip,
            sensor_metadata.get("sensor_id"),
            sensor_metadata.get("sensor_type"),
            sensor_metadata.get("sensor_class"),
            sensor_metadata.get("slice"),
            sensor_metadata.get("normal_rate_kbps", 0.0),
            observed_rate_kbps,
            anomaly,
        )

        self.event_queue.put(row)

    def _event_writer(self):
        """Persist queued events in batches with connection recovery."""

        conn = None
        batch = []
        stopping = False
        last_error = None
        insert_sql = """
            INSERT INTO events (
                timestamp, event_type, switch_id,
                source_mac, destination_mac,
                input_port, output_port, priority,
                sensor_ip, sensor_id, sensor_type,
                sensor_class, slice_name,
                normal_rate_kbps, observed_rate_kbps, anomaly
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """

        try:
            while True:
                if not batch and not stopping:
                    try:
                        item = self.event_queue.get(timeout=self.EVENT_BATCH_INTERVAL)
                    except Empty:
                        continue

                    if item is None:
                        stopping = True
                    else:
                        batch.append(item)

                if batch and not stopping:
                    deadline = time.monotonic() + self.EVENT_BATCH_INTERVAL

                    while len(batch) < self.EVENT_BATCH_SIZE:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break

                        try:
                            item = self.event_queue.get(timeout=remaining)
                        except Empty:
                            break

                        if item is None:
                            stopping = True
                            break

                        batch.append(item)

                if not batch:
                    if stopping:
                        break
                    continue

                # Persist off the event loop: a locked database must never
                # stall OpenFlow echo handling (that disconnects switches).
                try:
                    _run_blocking(self._write_batch, insert_sql, batch)
                    batch.clear()
                    last_error = None
                except Exception as exc:
                    message = f"{type(exc).__name__}: {exc}"
                    if message != last_error:
                        print(
                            "[DATABASE] Event batch write failed; retaining batch and retrying:",
                            message,
                        )
                        last_error = message
                    hub.sleep(1.0)

                if stopping and not batch:
                    break

        finally:
            if conn is not None:
                conn.close()

            print("[DATABASE] Event writer stopped")

    def _queue_flow_lifecycle(
        self,
        event_type,
        flow_key,
        cookie,
        metadata,
        removal_reason=None,
        duration_sec=None,
        duration_nsec=None,
        packet_count=None,
        byte_count=None,
    ):
        """Queue lifecycle evidence for asynchronous SQLite persistence."""
        metadata = metadata or {}
        switch_id = (
            flow_key[1] if flow_key is not None and len(flow_key) > 1 else metadata.get("switch_id")
        )
        if switch_id is None:
            return False

        row = (
            time.time(),
            event_type,
            int(switch_id),
            metadata.get("sensor_ip"),
            metadata.get("sensor_id"),
            metadata.get("sensor_type"),
            metadata.get("sensor_class"),
            metadata.get("slice_name"),
            metadata.get("source_mac"),
            metadata.get("destination_mac"),
            metadata.get("input_port"),
            metadata.get("output_port"),
            int(cookie),
            metadata.get("priority"),
            metadata.get("idle_timeout"),
            metadata.get("hard_timeout"),
            removal_reason,
            duration_sec,
            duration_nsec,
            packet_count,
            byte_count,
        )

        queue = getattr(self, "flow_lifecycle_queue", None)
        if queue is None:
            print(
                "[FLOW LIFECYCLE] Queue unavailable; "
                f"could not enqueue {event_type} cookie={int(cookie):#x}"
            )
            return False

        queue.put(row)
        return True

    def _flow_lifecycle_writer(self):
        """Persist flow lifecycle records in independent SQLite batches."""

        batch = []
        stopping = False
        last_error = None
        insert_sql = """
            INSERT INTO flow_lifecycle (
                timestamp, event_type, switch_id,
                sensor_ip, sensor_id, sensor_type,
                sensor_class, slice_name,
                source_mac, destination_mac,
                input_port, output_port, cookie,
                priority, idle_timeout, hard_timeout,
                removal_reason, duration_sec, duration_nsec,
                packet_count, byte_count
            )
            VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
        """

        while True:
            if not batch and not stopping:
                try:
                    item = self.flow_lifecycle_queue.get(timeout=self.FLOW_LIFECYCLE_BATCH_INTERVAL)
                except Empty:
                    continue

                if item is None:
                    stopping = True
                else:
                    batch.append(item)

            if batch and not stopping:
                deadline = time.monotonic() + self.FLOW_LIFECYCLE_BATCH_INTERVAL

                while len(batch) < self.FLOW_LIFECYCLE_BATCH_SIZE:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break

                    try:
                        item = self.flow_lifecycle_queue.get(timeout=remaining)
                    except Empty:
                        break

                    if item is None:
                        stopping = True
                        break

                    batch.append(item)

            if not batch:
                if stopping:
                    break
                continue

            try:
                _run_blocking(self._write_batch, insert_sql, batch)
                batch.clear()
                last_error = None

            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                if message != last_error:
                    print(
                        "[FLOW LIFECYCLE DATABASE] Batch write failed; "
                        "retaining batch and retrying:",
                        message,
                    )
                    last_error = message
                hub.sleep(1.0)

            if stopping and not batch:
                break

        print("[FLOW LIFECYCLE DATABASE] Writer stopped")
