from netpulse.core import prediction_reader, sampling_rate_control
from netpulse.head import sampling_rate_decider
from netpulse.head.sampling_rate_decider import SamplingRateDecider
from tests.helpers import RuntimeTest


class DeciderTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        self.decider = SamplingRateDecider()

    def ask(self, sensor="S", risk=0.9, kind="ESCALATING", now=0, congestion=0, confidence=1):
        return self.decider.evaluate(
            sensor, risk, kind, confidence, congestion, now, total_sensors=10
        )

    def test_risk_has_to_be_confirmed(self):
        self.assertEqual(self.ask()["action"], "no_change")
        self.assertEqual(self.ask()["action"], "escalated")
        self.assertEqual(sampling_rate_control.read_command("S")["interval_s"], 0.01)

    def test_congestion_and_low_confidence_prevent_it(self):
        for limit in ({"congestion": 0.9}, {"risk": 0.6, "confidence": 0.5}):
            with self.subTest(limit):
                self.assertEqual([self.ask(**limit)["interval"] for _ in range(3)], [0.5] * 3)

    def test_burst_ends_and_cools_down(self):
        self.ask()
        self.ask()
        self.assertEqual(self.ask(now=15)["reason"], "burst_ended")
        self.assertEqual(self.ask(now=16)["reason"], "cooldown")
        self.assertEqual(self.ask(now=21)["action"], "escalated")

    def test_recovered_sensor_slows_down(self):
        self.ask()
        self.ask()
        calm = [self.ask(risk=0.0, kind="NORMAL", now=now)["reason"] for now in (1, 2)]
        self.assertEqual(calm, ["holding", "risk_subsided"])

    def test_higher_risk_takes_the_only_place(self):
        for sensor, risk in (("weak", 0.7), ("weaker", 0.65), ("strong", 0.95)):
            self.ask(sensor, risk)
            result = self.ask(sensor, risk)
            self.assertEqual(result["interval"], 0.5 if sensor == "weaker" else 0.01)
        self.assertEqual(self.decider.states["weak"].interval, 0.5)

    def test_threshold_only_moves_within_its_limits(self):
        for justified, limit in ((False, 0.65), (True, 0.5)):
            for _ in range(400):
                self.decider.record_outcome(justified, now=0)
            self.assertEqual(self.decider.threshold, limit)
        self.assertEqual(self.decider.threshold, sampling_rate_decider.RISK_THRESHOLD)


class ConfidenceTest(RuntimeTest):
    def test_without_a_usable_prediction_the_rules_decide(self):
        usable = {"feature_coverage": 1.0, "boundary_distance": 0.4}
        for prediction, expected in (
            (usable, 0.7),
            ({**usable, "boundary_distance": 0.0}, 0.5),
            (None, 1.0),
            ({**usable, "stale": True}, 1.0),
            ({**usable, "not_applicable": True}, 1.0),
            ({**usable, "feature_coverage": 0.8}, 1.0),
        ):
            with self.subTest(prediction):
                self.assertEqual(prediction_reader.extract_confidence(prediction), expected)
