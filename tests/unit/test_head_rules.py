import unittest

from netpulse.head import (
    multi_reading,
    risk_ranking,
    rogue_sensor,
    root_cause,
    sensor_fault,
)
from netpulse.head.temporal_investigator import TemporalInvestigator
from netpulse.head.thresholds import evaluate

NUMERIC = {
    "type": "numeric",
    "critical_min": 0,
    "warning_min": 10,
    "warning_max": 90,
    "critical_max": 100,
}
STATES = {
    "type": "categorical",
    "allowed_states": ["OK", "ODD", "FIRE"],
    "warning_states": ["ODD"],
    "critical_states": ["FIRE"],
}


class ThresholdTest(unittest.TestCase):
    def test_numbers(self):
        for value, expected in (
            (50, "NORMAL"),
            (10, "WARNING"),
            (90, "WARNING"),
            (0, "CRITICAL"),
            (100.0, "CRITICAL"),
            (float("nan"), "INVALID_DATA"),
            (True, "INVALID_DATA"),
            ("50", "INVALID_DATA"),
            (None, "INVALID_DATA"),
        ):
            with self.subTest(value):
                self.assertEqual(evaluate(NUMERIC, value)[0], expected)

    def test_states(self):
        for value, expected in (
            ("OK", "NORMAL"),
            ("ODD", "WARNING"),
            ("FIRE", "CRITICAL"),
            ("ok", "INVALID_DATA"),
            (1, "INVALID_DATA"),
        ):
            with self.subTest(value):
                self.assertEqual(evaluate(STATES, value)[0], expected)


class SensorFaultTest(unittest.TestCase):
    def check(self, profile, samples):
        history = sensor_fault.HistoryStore()
        found = [
            sensor_fault.check_plausibility(profile, "S", value, now, history)[0]
            for now, value in samples
        ]
        return [fault for fault in found if fault]

    def test_a_flat_line_is_stuck(self):
        profile = {**NUMERIC, "plausibility": {"stuck_window": 5, "stuck_eps": 0.1}}
        self.assertEqual(self.check(profile, [(i, 50) for i in range(4)]), [])
        self.assertEqual(self.check(profile, [(i, 50) for i in range(5)]), ["SENSOR_FAULT_STUCK"])
        self.assertEqual(self.check(profile, [(i, 50 + i % 2) for i in range(50)]), [])

    def test_impossible_jump(self):
        profile = {**NUMERIC, "plausibility": {"max_rate_per_s": 5}}
        self.assertEqual(self.check(profile, [(0, 50), (1, 54)]), [])
        self.assertEqual(self.check(profile, [(0, 50), (1, 80)]), [sensor_fault.FAULT_RATE])

    def test_noise_during_fast_sampling_is_no_jump(self):
        limits = {"max_rate_per_s": 1, "stuck_eps": 0.1}
        self.assertEqual(sensor_fault.rate_limit(limits, 100), 1)
        self.assertGreater(sensor_fault.rate_limit(limits, 0.01), 100)

    def test_chatter(self):
        limits = {"chatter_window_s": 5, "chatter_max_transitions": 3}
        profile = {**STATES, "plausibility": limits}
        quick = [(i, "OK" if i % 2 else "ODD") for i in range(4)]
        slow = [(i * 10, state) for i, state in quick]
        self.assertEqual(self.check(profile, quick), ["SENSOR_FAULT_CHATTER"])
        self.assertEqual(self.check(profile, slow), [])


class MultiReadingTest(unittest.TestCase):
    SENSOR = {"channels": {"x": {**NUMERIC, "dual_check": {"pair": "y"}}, "y": NUMERIC}}

    def judge(self, **readings):
        channels = multi_reading.evaluate_multi(self.SENSOR, readings)["channels"]
        return multi_reading.pick_worst(channels)

    def test_second_probe_has_to_agree(self):
        self.assertEqual(self.judge(x=50, y=50), (None, "NORMAL"))
        self.assertEqual(self.judge(x=120, y=95), ("x", "CRITICAL"))
        self.assertEqual(self.judge(x=120, y=50), ("x", "UNCONFIRMED_CRITICAL"))

    def test_missing_channel_is_invalid(self):
        self.assertEqual(self.judge(x=50), ("y", "INVALID_DATA"))


class RootCauseTest(unittest.TestCase):
    def cause(self, tracker=None, **evidence):
        tracker = tracker or root_cause.RecurrenceTracker()
        return root_cause.classify(recurrence=tracker, sensor_id="S", now=100, **evidence)[0]

    def test_causes(self):
        disagreement = {"confirmations": [{"corroborated": False}]}
        for evidence, expected in (
            ({"validation_status": "REJECTED"}, "COMMUNICATION_DATA_CORRUPTION"),
            ({"fault": "SENSOR_FAULT_STUCK"}, "PROBE_BLOCKED_OR_DEAD"),
            (
                {"fault": "SENSOR_FAULT_STUCK", "pair_fault": "SENSOR_FAULT_STUCK"},
                "SHARED_SUPPLY_OR_WIRING_FAULT",
            ),
            ({"fault": "SENSOR_FAULT_CHATTER"}, "CONTACT_WEAR_SUSPECTED"),
            ({"dual_check": disagreement}, "CALIBRATION_DRIFT_SUSPECTED"),
            ({"decision": "CRITICAL"}, "LIMIT_EXCEEDED"),
            ({}, "UNKNOWN_DEGRADATION"),
        ):
            with self.subTest(expected):
                self.assertEqual(self.cause(**evidence), expected)

    def test_repeated_jumps_point_to_wiring(self):
        tracker = root_cause.RecurrenceTracker()
        causes = [self.cause(tracker, fault="SENSOR_FAULT_IMPLAUSIBLE_RATE") for _ in range(3)]
        self.assertEqual(causes, ["TRANSIENT_GLITCH_ONE_OFF"] * 2 + ["WIRING_EMI_RECURRING"])


class RogueTest(unittest.TestCase):
    def test_only_repeated_attempts_count(self):
        tracker = rogue_sensor.RogueTracker(window_s=30, threshold=3)
        self.assertFalse(tracker.record_attempt("a", 0)[0])
        self.assertFalse(tracker.record_attempt("a", 40)[0])
        self.assertFalse(tracker.record_attempt("a", 41)[0])
        self.assertEqual(tracker.record_attempt("a", 42), (True, 3))
        self.assertFalse(tracker.record_attempt("b", 42)[0])


class InvestigatorTest(unittest.TestCase):
    def follow(self, readings):
        investigator = TemporalInvestigator()
        for now, decision, value in readings:
            result = investigator.investigate("S", now, decision, value)
        return result

    def test_classification(self):
        steady = [(i, "WARNING", 5.0) for i in range(20)]
        for expected, readings in (
            ("INVESTIGATING", steady[:2]),
            ("NORMAL", [(i, "NORMAL", 5.0) for i in range(5)]),
            ("TRANSIENT", steady[:4]),
            ("PERSISTENT", steady),
            ("ESCALATING", [(i, "WARNING", 5.0 + i) for i in range(5)]),
            ("RECOVERING", [*steady, (20, "NORMAL", 5.0)]),
            ("INTERMITTENT", [(i, "WARNING" if i % 2 else "NORMAL", 5.0) for i in range(6)]),
        ):
            with self.subTest(expected):
                self.assertEqual(self.follow(readings)["classification"], expected)

    def test_silence_becomes_a_fault(self):
        investigator = TemporalInvestigator()
        for now in range(5):
            investigator.investigate("S", now, "NORMAL", 5.0)
        self.assertFalse(investigator.refresh_stale(6, 5, ["S", "never seen"])["S"]["is_fault"])
        result = investigator.refresh_stale(20, 5, ["S", "never seen"])
        self.assertEqual(list(result), ["S"])
        self.assertTrue(result["S"]["is_fault"] and result["S"]["stale"])


class RiskRankingTest(unittest.TestCase):
    def test_confirmed_faults_come_before_predictions(self):
        investigations = {"predicted": {"duration_s": 5}, "fault": {"is_fault": True}, "fine": None}
        predictions = {"predicted": {"escalation_probability": 0.99}}
        ranks = risk_ranking.rank(investigations, predictions)
        self.assertEqual(sorted(ranks, key=ranks.get), ["fault", "predicted", "fine"])

    def test_predictions_need_support(self):
        prediction = {"escalation_probability": 0.9}
        self.assertEqual(risk_ranking.predicted_risk(prediction, {"slope": 1}), 0.9)
        self.assertEqual(risk_ranking.predicted_risk(prediction, None), 0.3)
        self.assertEqual(risk_ranking.predicted_risk({**prediction, "stale": True}, None), 0)
        self.assertEqual(risk_ranking.predicted_risk(None, None), 0)
