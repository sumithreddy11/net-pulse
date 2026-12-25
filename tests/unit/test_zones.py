import unittest

from netpulse.head.zone_correlation import CommandWriter, ZoneCorrelator
from netpulse.head.zone_risk_correlator import ZoneRiskCorrelator

ZONES = {"boiler": {"sensors": ["a", "b", "c"], "critical_count": 2}}


class ZoneTest(unittest.TestCase):
    def setUp(self):
        self.correlator = ZoneCorrelator(ZONES, hold_s=30)

    def level(self, now=0, **decisions):
        return self.correlator.step(decisions, now)["boiler"]["level"]

    def test_critical_needs_independent_confirmation(self):
        self.assertEqual(self.level(a="WARNING"), "WATCH")
        self.assertEqual(self.level(a="CRITICAL"), "ALERT")
        self.assertEqual(self.level(a="CRITICAL", b="CRITICAL"), "CRITICAL")

    def test_faulty_sensors_and_strangers_are_no_evidence(self):
        self.assertEqual(self.level(a="SENSOR_FAULT_STUCK", b="INVALID_DATA"), "NORMAL")
        self.assertEqual(self.level(x="CRITICAL", y="CRITICAL"), "NORMAL")

    def test_falls_one_step_per_hold_period(self):
        self.level(0, a="CRITICAL", b="CRITICAL")
        levels = [self.level(now) for now in (10, 30, 40, 60, 90, 200)]
        self.assertEqual(levels, ["CRITICAL", "ALERT", "ALERT", "WATCH", "NORMAL", "NORMAL"])

    def test_sensors_without_a_zone(self):
        self.assertEqual(self.correlator.uncovered_sensors(["a", "z"]), ["z"])


class CommandTest(unittest.TestCase):
    def build(self, writer, level, now=0):
        zones = {"boiler": {"level": level, "members": ["a", "b"]}}
        return writer.build(zones, now)

    def test_command_follows_the_level(self):
        writer = CommandWriter({"WATCH": 3, "ALERT": 1, "CRITICAL": 1}, command_ttl_s=10)
        calm = self.build(writer, "NORMAL")
        self.assertEqual((calm["polling_floor_s"], calm["escalate_ips"]), (None, []))
        watch = self.build(writer, "WATCH")
        self.assertEqual((watch["polling_floor_s"], watch["escalate_ips"]), (3, []))
        alert = self.build(writer, "ALERT", now=50)
        self.assertEqual((alert["polling_floor_s"], alert["escalate_ips"]), (1, ["a", "b"]))
        self.assertEqual(alert["expires_at"], 60)

    def test_number_only_changes_with_the_content(self):
        writer = CommandWriter({"ALERT": 1, "CRITICAL": 1})
        numbers = [self.build(writer, level)["seq"] for level in ("ALERT", "CRITICAL", "NORMAL")]
        self.assertEqual(numbers, [1, 1, 2])


class RisingTogetherTest(unittest.TestCase):
    def test_one_rising_sensor_is_a_coincidence(self):
        correlator = ZoneRiskCorrelator(ZONES, {"a": "S1", "b": "S2", "c": "S3"})
        rising, flat = {"risk_score": 0.5, "slope": 1.0}, {"risk_score": 0.5, "slope": 0.0}
        self.assertFalse(correlator.evaluate({"S1": rising, "S2": flat})["boiler"]["correlated"])
        self.assertTrue(correlator.evaluate({"S1": rising, "S2": rising})["boiler"]["correlated"])
