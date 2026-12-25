import json

from netpulse import paths
from netpulse.controller import backup_path
from netpulse.controller.backup_path import ACTIVE, STANDBY, BackupPath
from tests.helpers import Clock, RuntimeTest


class BackupPathTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        config = json.loads(paths.config("backup_path").read_text())
        self.config = {
            **config,
            "enabled": True,
            "capacity_mbps": 100,
            "activate_util_pct": 45,
            "deactivate_util_pct": 25,
            "activate_hold_s": 2,
            "release_hold_s": 5,
            "min_active_s": 10,
        }
        self.clock = Clock()
        self.backup = BackupPath(self.write("backup.json", self.config), self.clock)
        self.backup.maybe_reload()

    def run_for(self, seconds, rate):
        """Every decision made while the primary link carries `rate` Mbit/s."""
        decisions = []
        for _ in range(seconds):
            self.clock.now += 1
            decisions.append(self.backup.update(rate))
        return [decision for decision in decisions if decision]

    def test_lasting_congestion_activates_and_relief_releases(self):
        self.assertEqual(self.run_for(2, 80), [])
        self.assertEqual(self.run_for(2, 80), ["ACTIVATE"])
        self.assertEqual(self.run_for(5, 10), [])
        self.assertEqual(self.run_for(10, 10), ["DEACTIVATE"])
        self.assertEqual(self.backup.state, STANDBY)

    def test_short_bursts_are_ignored(self):
        for _ in range(5):
            self.assertEqual(self.run_for(2, 80) + self.run_for(1, 5), [])

    def test_between_the_limits_nothing_changes(self):
        self.run_for(4, 80)
        self.assertEqual(self.run_for(60, 35), [])
        self.assertEqual(self.backup.state, ACTIVE)

    def test_link_failure_activates_without_waiting(self):
        self.backup.set_link(True, "port 1")
        self.assertEqual(self.backup.update(None), "ACTIVATE")
        self.assertEqual(self.run_for(60, 0), [])  # never released while the link is down
        self.backup.set_link(False)
        self.assertEqual(self.run_for(10, 0), ["DEACTIVATE"])

    def test_missing_measurements_change_nothing(self):
        self.run_for(4, 80)
        for value in (None, "x", -1, float("nan")):
            self.assertEqual(self.run_for(30, value), [])
        self.assertEqual(self.backup.state, ACTIVE)

    def test_rules_are_refreshed_only_while_active(self):
        self.assertFalse(self.backup.refresh_due())
        self.run_for(4, 80)
        self.assertTrue(self.backup.refresh_due())
        self.backup.last_refresh = self.clock.now
        self.assertFalse(self.backup.refresh_due())
        self.clock.now += self.config["refresh_s"]
        self.assertTrue(self.backup.refresh_due())

    def test_invalid_configuration_switches_it_off(self):
        path = self.write("bad.json", {**self.config, "deactivate_util_pct": 90})
        self.assertIsNone(BackupPath(path).maybe_reload())
        self.assertIsNone(BackupPath(self.runtime / "missing.json").maybe_reload())

    def test_one_rule_per_sensor_and_hop(self):
        rules = backup_path.flow_specs(self.config)
        self.assertEqual(len(rules), sum(len(s["hops"]) for s in self.config["sensors"]))
        for rule in rules:
            self.assertEqual(rule["match"]["eth_dst"], self.config["head_mac"])
            self.assertEqual(rule["match"]["ip_proto"], 17)
