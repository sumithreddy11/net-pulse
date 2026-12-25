import json
import time
import unittest

import numpy as np

from netpulse.core import prediction_reader
from netpulse.prediction import models, prediction_worker, training_data
from tests.helpers import RuntimeTest


class TrainingDataTest(unittest.TestCase):
    def test_whole_runs_are_held_out(self):
        *_, run_ids = training_data.build(training_data.simulate(runs=20, seed=1))
        training = training_data.training_rows(run_ids, seed=1)
        run_ids = np.array(run_ids)
        self.assertFalse(set(run_ids[training]) & set(run_ids[~training]))
        self.assertTrue(training.any() and not training.all())


class ModelTest(RuntimeTest):
    @classmethod
    def setUpClass(cls):
        cls.escalation, cls.time_to_critical = models.train()

    def predict(self, sensor):
        scales = {"S": models.DEFAULT_SCALE}
        return prediction_worker.predict_all(
            {"S": sensor}, self.escalation, self.time_to_critical, scales
        ).get("S")

    def test_better_than_guessing_on_unseen_runs(self):
        result = models.evaluate(self.escalation, self.time_to_critical, runs=30)
        self.assertGreater(result["precision"], 1.5 * result["share_escalating"])
        self.assertGreater(result["recall"], 0.5)

    def test_prediction_of_a_worsening_sensor(self):
        trend = {"classification": "ESCALATING", "duration_s": 8, "slope": 0.6, "risk_score": 0.9}
        prediction = self.predict({"investigation": trend, "value": 78.0})
        self.assertTrue(0 <= prediction["escalation_probability"] <= 1)
        self.assertGreaterEqual(prediction["time_to_critical"]["seconds_to_critical"], 0)

    def test_nothing_to_predict(self):
        trend = {"classification": "PERSISTENT"}
        self.assertIsNone(self.predict({"investigation": None}))
        for sensor, reason in (
            ({"value": "SMOKE"}, "categorical"),
            ({"value": 5.0, "latest_decision": "SENSOR_FAULT_STUCK"}, "faulty"),
            ({"value": 99.0, "latest_decision": "CRITICAL"}, "already critical"),
        ):
            with self.subTest(reason):
                prediction = self.predict({"investigation": trend, **sensor})
                self.assertTrue(prediction["not_applicable"])
                self.assertIn(reason, prediction["reason"])

    def test_unfamiliar_input_is_marked(self):
        strange = self.predict({"investigation": {"slope": 1e6}, "value": 1e6})
        self.assertLess(strange["feature_coverage"], 1)
        self.assertEqual(prediction_reader.extract_confidence(strange), 1.0)

    def test_every_numeric_sensor_has_a_scale(self):
        for sensor, (_, spread) in models.sensor_scales().items():
            with self.subTest(sensor):
                self.assertGreater(spread, 0)


class ReaderTest(RuntimeTest):
    def test_outdated_predictions_are_left_out(self):
        self.assertEqual(prediction_reader.read_predictions(), {})
        now = time.time()
        entries = {"new": {"ts": now}, "old": {"ts": now - 60}, "undated": {}}
        self.write("escalation_predictions.json", json.dumps({"predictions": entries}))
        self.assertEqual(list(prediction_reader.read_predictions()), ["new"])
