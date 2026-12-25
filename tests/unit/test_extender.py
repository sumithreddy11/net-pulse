import copy
from unittest.mock import patch

from netpulse import paths
from netpulse.extender import attach, descriptor, pipeline, planner
from tests.helpers import RuntimeTest


class PlannerTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        self.original = descriptor.load()

    def test_new_sensors_go_where_traffic_is_lowest(self):
        before = copy.deepcopy(self.original)
        new, placements = planner.extend(self.original, 1, {"gas": 2, "temperature": 1})
        self.assertEqual(self.original, before)
        self.assertEqual(new["switches"][-1], {"id": "cs6"})
        self.assertEqual(new["switch_links"][-1], ["cs5", "cs6"])
        loads = planner.loads_kbps(self.original)
        self.assertNotIn(max(loads, key=loads.get), {switch for _, _, switch in placements})
        self.assertEqual([p[0] for p in placements], ["SENSOR-011", "SENSOR-012", "SENSOR-013"])
        self.assertEqual(
            [s["ip"] for s in new["sensors"][-3:]], ["10.0.0.12", "10.0.0.13", "10.0.0.14"]
        )

    def test_new_types_get_their_own_zone(self):
        known = {sensor["sensor_type"] for sensor in self.original["sensors"]}
        zoned = {ip for zone in self.original["zones"].values() for ip in zone["sensors"]}
        self.assertTrue(known and zoned)
        new, _ = planner.extend(self.original, 0, {"gas": 2})
        self.assertEqual(new["zones"]["gas_zone_1"]["critical_count"], 1)

    def test_impossible_requests(self):
        with self.assertRaises(KeyError):
            planner.extend(self.original, 0, {"teapot": 1})
        with self.assertRaisesRegex(ValueError, "no room"):
            planner.extend(self.original, 0, {"gas": 250})

    def test_spreads_traffic_better_than_taking_turns(self):
        result = planner.compare_to_round_robin(self.original, 2, {"gas": 4, "temperature": 4})
        self.assertLessEqual(result["optimized_spread"], result["round_robin_spread"])


class DescriptorTest(RuntimeTest):
    def test_mistakes_are_found(self):
        for message, change in (
            ("duplicate sensor id", lambda s: s.update(id="SENSOR-002")),
            ("duplicate address", lambda s: s.update(ip="10.0.0.2")),
            ("unknown switch", lambda s: s.update(switch="cs9")),
        ):
            description = descriptor.load()
            change(description["sensors"][0])
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                descriptor.validate(description)


class PipelineTest(RuntimeTest):
    def plan(self):
        with patch.object(attach, "shell_pid", return_value="1"), patch.object(
            attach, "live_switches", return_value={f"cs{i}": 6653 + i for i in range(1, 6)}
        ):
            return pipeline.plan_extension(1, {"gas": 1})

    def test_planning_lists_the_commands(self):
        plan = self.plan()
        commands = "\n".join(plan["shell_plan"])
        self.assertEqual(plan["new_switches"], ["cs6"])
        self.assertIn("add-br cs6", commands)
        self.assertIn("patch-cs5-cs6", commands)
        self.assertIn("10.0.0.12/24", commands)

    def test_configuration_of_the_extended_network(self):
        plan = self.plan()
        pipeline.save_config(plan["new_descriptor"])
        self.assertEqual(len(descriptor.load()["sensors"]), 11)
        self.assertIn("10.0.0.12", self.read("extended_config/sensors.json")["sensors"])
        self.assertIn("SENSOR-011", self.read("extended_config/head_parameters.json")["sensors"])
        with patch.object(attach, "detach") as detach:
            pipeline.remove_extension()
        detach.assert_called_once()
        self.assertEqual(paths.config("sensors"), paths.CONFIG_DIR / "net10/sensors.json")

    def test_stops_at_the_first_failure(self):
        plan = self.plan()
        with patch.object(attach, "run", side_effect=RuntimeError("no switch")):
            report = pipeline.apply_extension(plan)
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["phases"]), 1)
        self.assertFalse((self.runtime / "extended_config").exists())

    def test_needs_a_running_network(self):
        with patch.object(attach, "shell_pid", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "not running"):
                pipeline.plan_extension(1, {})
