"""Runs the real HEAD as its own process and talks to it over UDP."""

import json
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import closing

from netpulse import paths
from tests.helpers import RuntimeTest

SENSORS = {
    "SENSOR-001": {
        "ip": "127.0.0.1",
        "type": "numeric",
        "parameter": "pressure",
        "unit": "bar",
        "warning_max": 8,
        "critical_max": 10,
    },
    "SENSOR-002": {"ip": "127.0.0.2", "type": "numeric", "parameter": "level", "unit": "%"},
}


class HeadTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        settings = {
            "protocol_version": 1,
            "simulation_only": True,
            "offline_after_s": 5,
            "max_clock_skew_s": 10,
        }
        registry = {profile["ip"]: {"sensor_id": sid} for sid, profile in SENSORS.items()}
        zones = {
            "zones": {"boiler": {"sensors": ["127.0.0.1"], "critical_count": 1}},
            "polling_floor": {"WATCH": 3, "ALERT": 1, "CRITICAL": 1},
        }
        with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as probe:
            probe.bind(("127.0.0.1", 0))
            self.address = probe.getsockname()
        self.database = self.runtime / "head.db"
        self.status = self.runtime / "status.json"
        command = {
            "--bind": self.address[0],
            "--port": self.address[1],
            "--config": self.write("parameters.json", {**settings, "sensors": SENSORS}),
            "--sensor-config": self.write("sensors.json", {"sensors": registry}),
            "--zones-config": self.write("zones.json", zones),
            "--db": self.database,
            "--status": self.status,
        }
        self.log = (self.runtime / "head.log").open("w+")
        self.addCleanup(self.log.close)
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(paths.ROOT / "netpulse/head/head_service.py"),
                *(str(word) for option in command.items() for word in option),
            ],
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(self.stop)
        self.wait_for(self.status.exists)
        self.run_id = str(uuid.uuid4())
        self.sent = 0

    def stop(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
        return self.process.wait(timeout=10)

    def wait_for(self, check, timeout=8):
        deadline = time.monotonic() + timeout
        while not check():
            self.assertLess(time.monotonic(), deadline, "the HEAD did not react in time")
            time.sleep(0.05)

    def send(self, source="127.0.0.1", raw=None, **changes):
        message = {
            "version": 1,
            "sensor_id": "SENSOR-001",
            "run_id": self.run_id,
            "sequence": 0,
            "timestamp": time.time(),
            "parameter": "pressure",
            "unit": "bar",
            "value": 3.0,
            **changes,
        }
        with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as sock:
            sock.bind((source, 0))
            self.sent += 1
            sock.sendto(raw or json.dumps(message).encode(), self.address)

    def handled(self):
        with closing(sqlite3.connect(self.database)) as db:
            tables = ("readings", "rejected_packets")
            return sum(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables)

    def rows(self, sql):
        self.wait_for(lambda: self.handled() == self.sent)
        self.assertEqual(self.stop(), 0)
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute(sql).fetchall()

    def test_readings_are_judged_and_stored(self):
        for sequence, value in enumerate((3.0, 9.0, 12.0, "x")):
            self.send(sequence=sequence, value=value)
        rows = self.rows("SELECT decision FROM readings ORDER BY id")
        self.assertEqual(
            [row[0] for row in rows], ["NORMAL", "WARNING", "CRITICAL", "INVALID_DATA"]
        )

    def test_repeated_and_late_packets_are_rejected(self):
        for sequence in (5, 5, 3, 6):
            self.send(sequence=sequence)
        rows = self.rows("SELECT validation_status FROM readings ORDER BY id")
        expected = ["ACCEPTED", "REJECTED", "REJECTED", "ACCEPTED"]
        self.assertEqual([row[0] for row in rows], expected)

    def test_malformed_and_foreign_packets_are_refused(self):
        self.send(raw=b"[]")
        self.send(raw=b"\xff\xfe")
        self.send(sensor_id="SENSOR-999")
        self.send(run_id="not a uuid")
        self.send(sequence=-1)
        self.send(version=2)
        self.send(unit="psi")
        self.send(timestamp=time.time() - 3600)
        for _ in range(3):
            self.send(source="127.0.0.2")  # pretends to be another sensor
        self.assertEqual(self.rows("SELECT COUNT(*) FROM rejected_packets"), [(11,)])
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM readings").fetchone(), (0,))
            reasons = db.execute("SELECT reason FROM rejected_packets ORDER BY id").fetchall()
            event = db.execute("SELECT source_ip, event_type FROM security_events").fetchone()
        self.assertEqual(event, ("127.0.0.2", "ROGUE_SENSOR_SUSPECTED"))
        self.assertIn("identity/source IP mismatch", reasons[-1][0])

    def test_critical_reading_reaches_the_controller_command(self):
        self.send(value=12.0)
        commands = self.runtime / "arbiter_commands.json"
        self.wait_for(lambda: json.loads(commands.read_text())["polling_floor_s"] == 1)
        self.assertEqual(self.read("arbiter_commands.json")["escalate_ips"], ["127.0.0.1"])
        sensors = json.loads(self.status.read_text())["sensors"]
        self.assertEqual(sensors["SENSOR-001"]["state"], "CRITICAL")
        self.assertEqual(sensors["SENSOR-002"]["state"], "OFFLINE")
        # The HEAD writes this file after the command.
        self.wait_for(
            lambda: self.read("arbiter_status.json")["zones"]["boiler"]["level"] == "CRITICAL"
        )

    def test_failed_shutdown_is_not_reported_as_success(self):
        self.status.unlink()
        self.status.mkdir()
        self.assertNotEqual(self.stop(), 0)
