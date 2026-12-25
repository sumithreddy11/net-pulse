import sqlite3
import time
from contextlib import closing
from unittest.mock import patch

from netpulse import paths
from netpulse.core import adaptive_core, decision_ledger
from netpulse.dashboard import diagnosis, layout, live, logs, network_api
from netpulse.dashboard.app import app
from netpulse.extender import catalog, descriptor, pipeline, planner
from netpulse.head.storage import Storage
from tests.helpers import RuntimeTest

SCHEMA = paths.ROOT / "netpulse/controller/schema.sql"


class DashboardTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        self.client = app.test_client()
        logs._cache.clear()
        network_api._summary.update(at=0.0, counts=None)
        self.now = time.time()

    def get(self, url, status=200):
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, url)
        return response.get_json()

    def add_rows(self, table, *rows):
        with closing(sqlite3.connect(paths.telemetry_db())) as db:
            db.executescript(SCHEMA.read_text())
            for row in rows:
                marks = ",".join("?" * len(row))
                db.execute(
                    f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks})", tuple(row.values())
                )
            db.commit()

    def add_reading(self, **row):
        storage = Storage(paths.head_db())
        defaults = {
            "receive_epoch": self.now,
            "source_ip": "10.0.0.1",
            "sensor_id": "SENSOR-001",
            "sequence": 1,
            "validation_status": "ACCEPTED",
            "payload_sha256": "",
        }
        storage.add_reading(**{**defaults, **row})
        storage.commit(force=True)
        storage.close()

    def publish_head(self, sensors, age=0):
        content = {"updated_epoch": self.now - age, "sensors": sensors}
        self.write("head/head_status.json", content)


class EmptyRuntimeTest(DashboardTest):
    def test_every_page_answers_before_anything_was_started(self):
        for rule in app.url_map.iter_rules():
            if "GET" not in rule.methods or rule.arguments:
                continue
            with self.subTest(rule.rule), self.client.get(rule.rule) as response:
                self.assertIn(response.status_code, (200, 400, 503))
        self.assertEqual(self.get("/api/status")["network_status"], "OFFLINE")
        self.assertFalse(self.get("/api/head")["available"])


class TrafficTest(DashboardTest):
    def port(self, age, rx, switch=1):
        return {
            "timestamp": self.now - age,
            "switch_id": switch,
            "port": 1,
            "rx_bytes": rx,
            "tx_bytes": 0,
        }

    def test_port_rates(self):
        for samples, expected in (
            ([(6, 0), (1, 5000)], ("VALID", 8.0)),
            ([(6, 5000), (1, 0)], ("RESET_REJECTED", 0)),
            ([(1, 5000)], ("BASELINE", 0)),
            ([(60, 0), (50, 5000)], ("STALE", 0)),
        ):
            paths.telemetry_db().unlink(missing_ok=True)
            self.add_rows("ports", *(self.port(*sample) for sample in samples))
            with self.subTest(expected):
                port = self.get("/api/metrics")["ports"][0]
                self.assertEqual((port["rate_status"], port["rx_rate"]), expected)

    def test_connected_switches(self):
        self.add_rows("ports", self.port(1, 5, 1), self.port(1, 5, 2), self.port(60, 5, 3))
        self.assertEqual(self.get("/api/status")["connected_switch_ids"], [1, 2])

    def test_newest_row_of_every_forwarding_rule(self):
        rule = {
            "switch_id": 1,
            "priority": 110,
            "input_port": 1,
            "source_mac": "aa",
            "destination_mac": "bb",
            "output_port": 2,
        }
        self.add_rows(
            "flows",
            *({**rule, "packets": n} for n in range(3)),
            {**rule, "switch_id": 2, "packets": 9},
            {**rule, "priority": 0, "packets": 99},
        )
        flows = self.get("/api/flows/latest")
        self.assertEqual([(f["switch"], f["packets"]) for f in flows], [(1, 2), (2, 9)])

    def test_repeated_detections_are_one_incident(self):
        base = {"switch_id": 1, "sensor_ip": "10.0.0.1", "anomaly": 1, "rate_sample_valid": 1}
        base |= {"normal_rate_kbps": 10, "observed_rate_kbps": 200, "priority": 210}
        self.add_rows("flows", *({**base, "timestamp": self.now - s} for s in (200, 195, 190, 5)))
        result = self.get("/api/anomalies")
        self.assertEqual(result["summary"]["detections"], 4)
        self.assertEqual(result["summary"]["inferred_incidents_30s"], 2)
        self.assertEqual(result["detections"][0]["rate_multiplier"], 20)


class LayoutTest(DashboardTest):
    def test_ports_of_the_original_network(self):
        shape = layout.build()
        self.assertEqual(shape["layout"]["pm"]["s5"]["hd"], 9)
        self.assertEqual(shape["layout"]["pm"]["s1"], {"s2": 1, "s3": 2, "s4": 3})
        self.assertEqual(len(shape["hosts"]), 11)

    def test_an_extension_does_not_renumber_existing_ports(self):
        before = layout.build()["layout"]["pm"]
        new, _ = planner.extend(descriptor.load(), 1, {"gas": 3})
        self.write("extended_config/topology_descriptor.json", new)
        after = layout.build()["layout"]["pm"]
        for switch, ports in before.items():
            self.assertLessEqual(ports.items(), after[switch].items())
        self.assertEqual(after["s5"]["s6"], 10)

    def test_bigger_networks_show_switches_from_one(self):
        with patch.dict("os.environ", {"SDN_NETWORK": "net50"}):
            self.assertEqual(len(layout.build()["hosts"]), 51)
            self.add_rows("ports", {"timestamp": self.now, "switch_id": 2003, "port": 1})
            self.assertEqual(self.get("/api/status")["connected_switch_ids"], [3])
            self.assertEqual(live.number_switches_from_one({"switch": 2005}), {"switch": 5})


class SensorPagesTest(DashboardTest):
    def test_outdated_status_is_not_shown_as_current(self):
        sensor = {"latest_decision": "NORMAL", "communication_state": "ONLINE", "age_s": 1}
        self.publish_head({"SENSOR-001": sensor})
        self.assertEqual(self.get("/api/sensors")["sensors"][0]["communication_state"], "ONLINE")
        self.publish_head({"SENSOR-001": sensor}, age=60)
        shown = self.get("/api/sensors")["sensors"][0]
        self.assertEqual(shown["communication_state"], "UNKNOWN")
        self.assertGreater(shown["age_s"], 60)

    def test_history_marks_when_a_fault_begins_and_ends(self):
        for number, decision in enumerate(("NORMAL", "WARNING", "WARNING", "NORMAL")):
            self.add_reading(
                receive_epoch=self.now + number, decision=decision, value_json=str(number)
            )
        result = self.get("/api/sensors/history?sensor_id=SENSOR-001")
        events = [point.get("event") for point in result["points"]]
        self.assertEqual(events, [None, "fault_onset", None, "recovery"])
        self.get("/api/sensors/history", status=400)

    def test_incident_starts_and_clears(self):
        def measured(state):
            sensor = {"sensor_id": "SENSOR-001", "value": 91.23456, "unit": "C"}
            sensor |= {"measurement_state": state, "communication_state": "ONLINE"}
            sensor["investigation"] = {"duration_s": 30}
            adaptive_core.publish(
                self.runtime / "arbiter_status.json", measurements={"10.0.0.1": sensor}, zones={}
            )
            return self.get("/api/incidents")

        found = measured("CRITICAL")
        self.assertEqual(found["counters"]["critical_measurements"], 1)
        incident = next(e for e in found["active"] if e["category"] == "measurement")
        self.assertEqual(incident["value"], 91.23)
        self.assertAlmostEqual(incident["detected_at"], self.now - 30, delta=2)
        cleared = measured("NORMAL")
        self.assertEqual(cleared["counters"]["critical_measurements"], 0)
        states = [e["state"] for e in cleared["history"] if e["category"] == "measurement"]
        self.assertEqual(states, ["NORMAL", "CRITICAL"])


class DiagnosisTest(DashboardTest):
    def test_known_problem_of_the_sensor_type(self):
        types = catalog.load()
        found = diagnosis.diagnose(
            types, "S", "gas", "SENSOR_FAULT_STUCK", "PROBE_BLOCKED_OR_DEAD", "The probe ..."
        )
        self.assertEqual(found["fault_code"], "SENSOR_FAULT_STUCK")
        self.assertTrue(found["recommended_action"])

    def test_network_problems_get_no_sensor_advice(self):
        cause = "COMMUNICATION_DATA_CORRUPTION"
        found = diagnosis.diagnose({}, "S", "gas", "INVALID_DATA", cause, "Check the path")
        self.assertEqual(found["recommended_action"], "Check the path")
        self.assertFalse(found["specific"])


class LogTest(DashboardTest):
    def test_search_and_export(self):
        self.add_rows(
            "events",
            {"timestamp": self.now, "event_type": "LINK_DOWN", "switch_id": 3, "input_port": 2},
            {"timestamp": self.now - 9999, "event_type": "SWITCH_UP", "switch_id": 1},
            {"timestamp": self.now, "event_type": "PACKET_IN", "switch_id": 1},
        )
        self.assertEqual(self.get("/api/logs?source=controller.events")["total"], 2)
        self.assertEqual(self.get("/api/logs?severity=warning")["total"], 1)
        self.assertEqual(self.get("/api/logs?mode=historical")["total"], 1)
        self.assertEqual(self.get("/api/logs?q=link_down&entity=s3")["total"], 1)
        self.assertEqual(self.get("/api/logs?page=x")["page"], 1)
        text = self.client.get("/api/logs/export?q=link_down").get_data(as_text=True)
        self.assertEqual(len(text.strip().splitlines()), 2)

    def test_secrets_and_formulas(self):
        self.write("logs/predictions.log", "=1+1 token=abc123 me@example.com\n")
        text = self.client.get("/api/logs/export").get_data(as_text=True)
        self.assertNotIn("abc123", text)
        self.assertNotIn("me@example.com", text)
        self.assertIn("'=1+1", text)

    def test_decisions(self):
        ledger = decision_ledger.Ledger()
        ledger.add({"ts": self.now, "kind": "ZONE_LEVEL", "trigger": "NORMAL -> ALERT"})
        ledger.close()
        self.assertEqual(len(self.get("/api/decisions?kind=ZONE_LEVEL")["decisions"]), 1)
        self.assertEqual(self.get("/api/logs?severity=WARNING")["total"], 1)


class ExtenderTest(DashboardTest):
    def post(self, path="apply", **options):
        response = self.client.post(f"/api/topology/{path}", **options)
        return response.status_code

    def test_requests_from_elsewhere_are_refused(self):
        self.assertEqual(self.post(data="{}"), 415)
        remote = {"REMOTE_ADDR": "192.0.2.7"}
        self.assertEqual(self.post(json={}, environ_base=remote), 403)
        with patch.dict("os.environ", {"SDN_NETWORK": "net50"}):
            self.assertEqual(self.post(json={}), 409)

    def test_only_a_previewed_plan_runs_and_only_once(self):
        plan = dict.fromkeys(
            ("new_switches", "placements", "shell_plan", "load_comparison", "head_cmdline")
        )
        self.assertEqual(self.post(json={"shell_plan": ["reboot"]}), 400)
        with patch.object(pipeline, "plan_extension", return_value=plan), patch.object(
            pipeline, "apply_extension", return_value={"ok": True}
        ) as run:
            self.assertEqual(self.post("preview", json={"add_switches": 1}), 200)
            self.assertEqual(self.post(json={"shell_plan": ["reboot"]}), 200)
            run.assert_called_once_with(plan)
            self.assertEqual(self.post(json={}), 400)

    def test_nonsense_is_answered_with_an_error(self):
        for body in ([], {"add_switches": "many"}, {"add_sensors": 5}):
            with self.subTest(body):
                self.assertEqual(self.post("preview", json=body), 400)
