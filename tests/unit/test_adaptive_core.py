import json
import os
import time
from unittest.mock import patch

from netpulse.core import adaptive_core
from tests.helpers import Clock, RuntimeTest


class AdaptiveStateTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.state = adaptive_core.AdaptiveState(adaptive_core.DEFAULTS, self.clock)

    def test_speeds_up_at_once(self):
        self.assertEqual(self.state.update(5), ("LOW", 5))
        self.assertEqual(self.state.update(90), ("HIGH", 1))

    def test_slows_down_one_step_at_a_time(self):
        self.state.update(90)
        self.assertEqual(self.state.update(1)[0], "HIGH")  # too early
        self.clock.now += 11
        self.assertEqual(self.state.update(1)[0], "MEDIUM")
        self.assertEqual(self.state.update(1)[0], "MEDIUM")
        self.clock.now += 11
        self.assertEqual(self.state.update(1)[0], "LOW")

    def test_does_not_flap_around_a_limit(self):
        self.state.update(21)
        for utilisation in (19, 21, 18, 20, 19):
            self.clock.now += 11
            self.assertEqual(self.state.update(utilisation)[0], "MEDIUM")
        self.assertEqual(self.state.transitions, 1)


class ConfigTest(RuntimeTest):
    def test_environment_overrides_the_file(self):
        path = self.write("adaptive.json", {"low_threshold": 10, "unknown": 1})
        with patch.dict(os.environ, {"SDN_HIGH_THRESHOLD": "60", "SDN_ADAPTIVE_PORTS": "1,2"}):
            config = adaptive_core.load_config(path)
        self.assertEqual((config["low_threshold"], config["high_threshold"]), (10, 60))
        self.assertEqual(config["ports"], [1, 2])
        self.assertNotIn("unknown", config)

    def test_impossible_limits_fall_back_to_the_defaults(self):
        path = self.write("adaptive.json", {"low_threshold": 80, "high_threshold": 20})
        config = adaptive_core.load_config(path)
        self.assertEqual((config["low_threshold"], config["high_threshold"]), (20.0, 70.0))


class PublishTest(RuntimeTest):
    def test_only_recent_files_are_used(self):
        path = self.runtime / "status.json"
        self.assertIsNone(adaptive_core.read_published(path))
        self.assertTrue(adaptive_core.publish(path, state="LOW"))
        self.assertEqual(adaptive_core.read_published(path)["state"], "LOW")
        path.write_text(json.dumps({"state": "LOW", "updated_at": time.time() - 60}))
        self.assertIsNone(adaptive_core.read_published(path))
        path.write_text("{broken")
        self.assertIsNone(adaptive_core.read_published(path))


class CommandTest(RuntimeTest):
    def command(self, **changes):
        command = {"issued_at": 100, "expires_at": 110, "polling_floor_s": 1, "escalate_ips": ["a"]}
        return adaptive_core.validate_command({**command, **changes}, now=101)

    def test_valid(self):
        self.assertEqual(self.command(), (1, {"a"}))
        self.assertEqual(self.command(polling_floor_s=None, escalate_ips=None), (None, set()))

    def test_doubtful_commands_are_refused(self):
        for changes in (
            {"expires_at": 100.5},
            {"expires_at": float("nan")},
            {"issued_at": 200, "expires_at": 300},
            {"polling_floor_s": 0.1},
            {"polling_floor_s": True},
            {"escalate_ips": "10.0.0.1"},
            {"escalate_ips": [1]},
            {"escalate_ips": ["x"] * 1000},
        ):
            with self.subTest(changes):
                self.assertIsNone(self.command(**changes))
        for data in (None, [], {}, {"expires_at": "soon"}):
            self.assertIsNone(adaptive_core.validate_command(data, 101))


class RateTest(RuntimeTest):
    def test_busier_direction_counts(self):
        rate = adaptive_core.rate_from_samples((12, 1_000_000, 3_000_000), (10, 0, 500_000))
        self.assertEqual(rate, 10.0)

    def test_restarted_counters_are_not_negative(self):
        self.assertEqual(adaptive_core.rate_from_samples((12, 5, 5), (10, 900, 900)), 0)
        self.assertEqual(adaptive_core.rate_from_samples((10, 5, 5), (10, 0, 0)), 0)
