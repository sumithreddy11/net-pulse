import json
import random
import time
import uuid

from netpulse import paths
from netpulse.core import sampling_rate_control, scenario_control
from netpulse.head.thresholds import evaluate
from netpulse.sensors import scenario_plan, scenarios, sender
from netpulse.sensors.measurements import make_measurement
from tests.helpers import RuntimeTest


class MeasurementTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        self.sensors = json.loads(paths.config("head_parameters").read_text())["sensors"]

    def measure(self, sensor_id, scenario, sequence=20, elapsed_s=0.0, seed=1, **options):
        return make_measurement(
            self.sensors[sensor_id],
            sensor_id,
            sequence,
            str(uuid.uuid4()),
            scenario,
            random.Random(seed),
            elapsed_s,
            **options,
        )

    def test_basic_scenarios_lead_to_the_decision_they_are_named_after(self):
        expected = {"normal": "NORMAL", "critical": "CRITICAL", "invalid": "INVALID_DATA"}
        for sensor_id, profile in self.sensors.items():
            for scenario, decision in expected.items():
                with self.subTest(sensor=sensor_id, scenario=scenario):
                    value = self.measure(sensor_id, scenario)["value"]
                    self.assertEqual(evaluate(profile, value)[0], decision)

    def test_boundary_scenarios_stay_on_their_side_of_the_limit(self):
        for sensor_id, profile in self.sensors.items():
            if profile["type"] != "numeric" or profile.get("warning_max") is None:
                continue
            with self.subTest(sensor_id):
                below = self.measure(sensor_id, "boundary_just_below_warning")["value"]
                above = self.measure(sensor_id, "boundary_just_above_warning")["value"]
                self.assertEqual(evaluate(profile, below)[0], "NORMAL")
                self.assertNotEqual(evaluate(profile, above)[0], "NORMAL")

    def test_same_seed_same_reading(self):
        values = [self.measure("SENSOR-001", "normal", seed=7)["value"] for _ in range(2)]
        self.assertEqual(*values)
        self.assertNotEqual(values[0], self.measure("SENSOR-001", "normal", seed=8)["value"])

    def test_drift_reaches_the_limit_in_time_not_in_packets(self):
        profile = {"type": "numeric", "baseline": 10.0, "warning_max": 20.0}
        self.assertEqual(scenarios.drift_value(profile, 0), 10.0)
        self.assertAlmostEqual(scenarios.drift_value(profile, scenarios.DRIFT_TO_LIMIT_S), 20.0)

    def test_outages_leave_packets_out(self):
        self.assertIsNone(self.measure("SENSOR-001", "sensor_restart", sequence=0))
        self.assertIsNotNone(self.measure("SENSOR-001", "sensor_restart", sequence=50))
        self.assertIsNone(self.measure("SENSOR-001", "firmware_update", elapsed_s=6))
        self.assertIsNotNone(self.measure("SENSOR-001", "firmware_update", elapsed_s=20))

    def test_unknown_scenario(self):
        with self.assertRaises(ValueError):
            self.measure("SENSOR-001", "explode")


class SenderTest(RuntimeTest):
    def test_finds_a_sensor_by_host_or_address(self):
        sensors, parameters = sender.load_registry()
        self.assertEqual(set(parameters), {s["sensor_id"] for s in sensors.values()})
        for name in ("ch1", "h1", "10.0.0.1"):
            self.assertEqual(sender.find_sensor(sensors, name), "SENSOR-001")
        with self.assertRaises(ValueError):
            sender.find_sensor(sensors, "ch99")

    def test_message_is_strict_json(self):
        message = json.loads(sender.encode({"value": 1.5}))
        self.assertEqual(len(message["tx_monotonic_ns"]), 20)
        with self.assertRaises(ValueError):
            sender.encode({"value": float("nan")})


class ScenarioPlanTest(RuntimeTest):
    SENSORS = [f"SENSOR-{number:03d}" for number in range(1, 21)]

    def test_same_seed_same_plan(self):
        plan = scenario_plan.assign(self.SENSORS, 5, 0.25)
        self.assertEqual(plan, scenario_plan.assign(reversed(self.SENSORS), 5, 0.25))
        faulty = [scenario for scenario in plan.values() if scenario != "normal"]
        self.assertEqual(len(faulty), 5)
        self.assertLessEqual(set(faulty), set(scenarios.FAULT_SCENARIOS))

    def test_plan_is_written_down(self):
        plan = scenario_plan.write(self.runtime / "runs/plan.json", self.SENSORS, 5)
        self.assertEqual(self.read("runs/plan.json"), plan)
        self.assertEqual(set(plan["assignments"].values()), {"normal"})
        with self.assertRaises(ValueError):
            scenario_plan.assign(self.SENSORS, 5, 1.5)


class CommandTest(RuntimeTest):
    def test_fast_sampling_is_acknowledged_and_ends_by_itself(self):
        rate = sampling_rate_control.SenderRateController("S", check_interval_s=0)
        self.assertEqual(rate.current_interval(), 0.5)
        sampling_rate_control.issue_command("S", 0.05, ttl_s=0.1)
        self.assertEqual(rate.current_interval(), 0.05)
        self.assertEqual(sampling_rate_control.read_ack("S")["effective_interval_s"], 0.05)
        time.sleep(0.12)
        self.assertEqual(rate.current_interval(), 0.5)

    def test_unknown_intervals_are_refused(self):
        with self.assertRaises(ValueError):
            sampling_rate_control.issue_command("S", 0.0001)

    def test_scenario_stays_until_the_next_command(self):
        controller = scenario_control.SenderScenarioController("S", check_interval_s=0)
        self.assertEqual(controller.current(), ("normal", {}))
        first = scenario_control.issue_command("S", "critical")
        self.assertEqual(controller.current()[0], "critical")
        self.assertEqual(controller.current()[0], "critical")
        second = scenario_control.issue_command("S", "normal")
        self.assertEqual(second["version"], first["version"] + 1)
        self.assertEqual(controller.current()[0], "normal")
        with self.assertRaises(ValueError):
            scenario_control.issue_command("S", "explode")
