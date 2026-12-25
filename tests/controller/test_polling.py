import time

from netpulse import paths
from netpulse.controller import controller
from tests.controller.fakes import ControllerTest


class HeadCommandTest(ControllerTest):
    def command(self, **changes):
        now = time.time()
        command = {"boot": 1, "seq": 1, "issued_at": now, "expires_at": now + 10}
        command |= {"polling_floor_s": 1, "escalate_ips": ["10.0.0.1"], **changes}
        self.write("arbiter_commands.json", command)
        self.app._arbiter_refresh()

    def test_applied_and_acknowledged(self):
        self.assertEqual(self.app._effective_polling_interval(), 5)
        self.command()
        self.assertEqual(self.app._effective_polling_interval(), 1)
        self.assertEqual(self.app._arbiter_escalated, {"10.0.0.1"})
        self.assertEqual(self.read("arbiter_ack.json")["state"], "applied")

    def test_never_slows_polling_down(self):
        self.app.polling_interval = 1
        self.command(polling_floor_s=30)
        self.assertEqual(self.app._effective_polling_interval(), 1)

    def test_expired_command_is_dropped_and_reported(self):
        self.command()
        self.command(expires_at=time.time() - 1)
        self.assertEqual(self.app._effective_polling_interval(), 5)
        self.assertEqual(self.app._arbiter_escalated, set())
        self.assertEqual(self.read("arbiter_ack.json")["state"], "expired")
        events = (self.runtime / "controller_events.jsonl").read_text()
        self.assertIn("ARBITER_FAILSAFE_REVERT", events)

    def test_damaged_command_changes_nothing(self):
        for content in ("{broken", "[]", {"expires_at": "x"}):
            self.write("arbiter_commands.json", content)
            self.app._arbiter_refresh()
            self.assertEqual(self.app._effective_polling_interval(), 5)


class SwitchOrderTest(ControllerTest):
    def polled(self, now):
        return [switch.id for switch in self.app._edf_select_datapaths(now)]

    def test_switch_is_as_important_as_its_most_important_sensor(self):
        by_class = {sensor["class"]: ip for ip, sensor in self.app.sensors.items()}
        self.app._edf_learn_switch_tier(3, by_class["ROUTINE"])
        self.assertEqual(self.app._edf_switch_tier[3], "NORMAL")
        self.app._edf_learn_switch_tier(3, by_class["SAFETY"])
        self.app._edf_learn_switch_tier(3, by_class["ROUTINE"])
        self.assertEqual(self.app._edf_switch_tier[3], "SAFETY_CRITICAL")
        self.assertEqual(self.polled(100), [])
        self.assertEqual(self.polled(101), [3])
        self.assertIn(3, self.polled(105))

    def test_disconnected_switches_are_not_polled(self):
        self.polled(100)
        del self.app.datapaths[1]
        self.assertNotIn(1, self.polled(200))


class AdaptivePollingTest(ControllerTest):
    def test_busy_link_shortens_the_interval(self):
        self.app._update_adaptive_polling(0.9 * self.app.link_capacity_mbps)
        self.assertEqual((self.app.network_state, self.app.polling_interval), ("HIGH", 1))
        self.assertEqual(self.read("adaptive_status.json")["polling_interval"], 1)

    def test_invalid_rates_keep_the_last_decision(self):
        self.app._update_adaptive_polling(0.9 * self.app.link_capacity_mbps)
        for rate in (None, "x", True, -1, float("nan"), float("inf")):
            self.app._update_adaptive_polling(rate)
        self.assertEqual(self.app.network_state, "HIGH")
        self.assertEqual(self.app.maximum_rate_mbps, 0.9 * self.app.link_capacity_mbps)


class SensorIdentityTest(ControllerTest):
    OTHER = "00:00:00:00:00:77"

    def test_new_address_replaces_the_old_one_and_survives_a_restart(self):
        self.assertEqual(self.app._sensor_ip_from_mac("00:00:00:00:00:01"), "10.0.0.1")
        self.app._learn_sensor_mapping(self.OTHER, "10.0.0.1")
        self.assertIsNone(self.app._sensor_ip_from_mac("00:00:00:00:00:01"))
        restarted = controller.TelemetryApp()
        self.addCleanup(restarted.close)
        self.assertEqual(restarted._sensor_ip_from_mac(self.OTHER), "10.0.0.1")

    def test_impossible_addresses_are_refused(self):
        for mac in ("", "x", "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "01:00:00:00:00:01"):
            self.assertIsNone(self.app._learn_sensor_mapping(mac, "10.0.0.1"))
        self.assertIsNone(self.app._learn_sensor_mapping(self.OTHER, "10.9.9.9"))

    def test_bigger_networks_refuse_a_borrowed_identity(self):
        self.app.strict_identity = True
        self.assertIsNone(self.app._learn_sensor_mapping(self.OTHER, "10.0.0.1"))
        self.assertIsNone(self.app._learn_sensor_mapping("00:00:00:00:00:02", "10.0.0.1"))

    def test_registry_is_read_again_after_an_extension(self):
        original = paths.config("sensors").read_text()
        self.write("extended_config/sensors.json", original.replace("10.0.0.9", "10.0.0.99"))
        self.app._load_sensor_config()
        self.assertIn("10.0.0.99", self.app.sensors)
