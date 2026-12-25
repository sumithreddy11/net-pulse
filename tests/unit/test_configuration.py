import json
import os
import unittest
from unittest.mock import patch

from netpulse import paths
from netpulse.core import arbiter_config
from netpulse.extender import catalog, descriptor
from netpulse.network import profiles, validate_profile
from tests.helpers import RuntimeTest


class PathsTest(RuntimeTest):
    def test_unknown_network_is_refused(self):
        with patch.dict(os.environ, {"SDN_NETWORK": "net7"}), self.assertRaises(ValueError):
            paths.network()

    def test_extended_configuration_wins_only_for_the_running_network(self):
        original = paths.config("sensors")
        extended = self.write("extended_config/sensors.json", {})
        self.assertEqual(paths.config("sensors"), extended)
        self.assertEqual(paths.config("sensors", "net10"), original)


class ShippedConfigurationTest(RuntimeTest):
    """The files in config/ describe the same sensors everywhere."""

    def load(self, network, name):
        return json.loads(paths.config(name, network).read_text())

    def test_sensors_match_the_head_and_the_zones(self):
        for name, network in profiles.NETWORKS.items():
            with self.subTest(name):
                registry = self.load(name, "sensors")["sensors"]
                parameters = self.load(name, "head_parameters")["sensors"]
                self.assertEqual(len(registry), network.sensors)
                self.assertNotIn(network.head_ip, registry)
                self.assertEqual(
                    {(ip, sensor["sensor_id"]) for ip, sensor in registry.items()},
                    {(profile["ip"], sid) for sid, profile in parameters.items()},
                )
                zones = self.load(name, "arbiter")["zones"].values()
                self.assertTrue(zones)
                self.assertLessEqual({ip for z in zones for ip in z["sensors"]}, set(registry))

    def test_zone_settings_need_no_repair(self):
        for name in profiles.NETWORKS:
            with self.subTest(name), patch.dict(os.environ, {"SDN_NETWORK": name}):
                self.assertEqual(arbiter_config.load_config()["config_warnings"], [])

    def test_backup_path_covers_every_hop_with_the_right_head(self):
        for name, network in profiles.NETWORKS.items():
            with self.subTest(name):
                config = self.load(name, "backup_path")
                self.assertEqual(config["head_mac"], network.head_mac)
                self.assertTrue(config["sensors"])
                classes = self.load(name, "sensors")["classes"].values()
                highest = 200 + max(sensor_class["priority"] for sensor_class in classes)
                self.assertGreater(config["priority"], highest)  # also for sensors in trouble
                switches = set(network.dpids.values())
                for sensor in config["sensors"]:
                    self.assertLessEqual({hop["switch"] for hop in sensor["hops"]}, switches)

    def test_profiles_match_the_topology(self):
        for name in ("net50", "net100"):
            with self.subTest(name):
                validate_profile.validate_profile(name)

    def test_descriptor_produces_the_shipped_files(self):
        description = descriptor.load()
        sensors = descriptor.to_sensors_json(description)["sensors"]
        self.assertEqual(sensors, self.load("net10", "sensors")["sensors"])
        self.assertEqual(
            descriptor.to_arbiter_zones(description), self.load("net10", "arbiter")["zones"]
        )

    def test_catalog(self):
        types = catalog.load()
        self.assertIn("gas", types)
        with self.assertRaisesRegex(KeyError, "unknown sensor type"):
            catalog.get(types, "teapot")


class ArbiterConfigTest(RuntimeTest):
    def load(self, content):
        path = self.write("zones.json", content)
        with patch.dict(os.environ, {"SDN_ARBITER_CONFIG": str(path)}):
            return arbiter_config.load_config()

    def test_broken_zones_are_dropped_and_reported(self):
        config = self.load(
            {
                "zones": {
                    "good": {"sensors": ["a", "b", "a"], "critical_count": 9},
                    "empty": {"sensors": []},
                    "text": "x",
                }
            }
        )
        self.assertEqual(config["zones"], {"good": {"sensors": ["a", "b"], "critical_count": 2}})
        self.assertGreaterEqual(len(config["config_warnings"]), 4)

    def test_unreadable_file_gives_safe_defaults(self):
        for content in ("{broken", "[]"):
            with self.subTest(content):
                config = self.load(content)
                self.assertEqual(config["zones"], {})
                self.assertTrue(config["config_warnings"])


if __name__ == "__main__":
    unittest.main()
