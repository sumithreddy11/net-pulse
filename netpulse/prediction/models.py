"""Two small models: will a sensor escalate, and how long until it is critical?

Both are trained on synthetic data when the worker starts, which takes a few seconds. Their
output is advice for the dashboard. It never raises, hides or changes an alarm.

    python3 -m netpulse.prediction.models     test both on data they were not trained on
"""

import json

import numpy as np
from sklearn.ensemble import GradientBoostingClassifier, GradientBoostingRegressor

from netpulse import paths
from netpulse.prediction import training_data

DEFAULT_SCALE = (50.0, 15.0)
NOT_NUMERIC = "categorical value -- this model only scores numeric sensors"
NOT_TRENDING = "no escalating trend, so there is no time to critical to estimate"


def sensor_scales():
    """{sensor id: (normal value, spread)}, so different units look alike to the models."""
    scales = {}
    sensors = json.loads(paths.config("head_parameters").read_text())["sensors"]
    for sensor_id, profile in sensors.items():
        baseline = profile.get("baseline")
        critical = next(
            (
                profile[key]
                for key in ("critical_max", "critical_min", "critical_value")
                if profile.get(key) is not None
            ),
            None,
        )
        if profile.get("type") != "categorical" and None not in (baseline, critical):
            scales[sensor_id] = (float(baseline), abs(critical - baseline) / 3.0 or 1.0)
    return scales


def features_of(investigation, value, scale):
    normal, spread = scale
    return [
        investigation.get("duration_s") or 0.0,
        investigation.get("recurrence_count") or 0,
        abs(investigation.get("slope") or 0.0),
        investigation.get("risk_score") or 0.0,
        (value - normal) / spread if value is not None else 0.0,
    ]


class Model:
    """Remembers the range of its training data to recognise inputs it knows nothing about."""

    estimator = None

    def fit(self, features, targets):
        self.model = self.estimator(n_estimators=50, max_depth=3, random_state=0)
        self.model.fit(features, targets)
        low, high = np.percentile(features, [1, 99], axis=0)
        self.ranges = list(zip(low.tolist(), high.tolist()))
        return self

    def coverage(self, features):
        """(share of features inside the training range, how far the worst one is outside)."""
        excess = []
        for value, (low, high) in zip(features, self.ranges):
            outside = max(low - value, value - high, 0.0)
            excess.append(outside / ((high - low) or 1e-9))
        return sum(e == 0 for e in excess) / len(excess), max(excess)


class EscalationModel(Model):
    estimator = GradientBoostingClassifier

    def probability(self, features):
        return float(self.model.predict_proba(np.array([features]))[0, 1])

    def predict(self, investigation, value, scale=DEFAULT_SCALE):
        result = {"escalation_probability": None}
        if value is not None and not isinstance(value, (int, float)):
            return {**result, "not_applicable": True, "reason": NOT_NUMERIC}
        features = features_of(investigation, value, scale)
        probability = self.probability(features)
        coverage, excess = self.coverage(features)
        distance = abs(probability - 0.5) * 2
        label = "nominal"
        if coverage < 1.0:
            label = "low_confidence_out_of_distribution_input"
        elif distance < 0.3:
            label = "low_confidence_near_decision_boundary"
        return {
            **result,
            "escalation_probability": round(probability, 4),
            "confidence_label": label,
            "feature_coverage": round(coverage, 3),
            "out_of_range_excess": round(excess, 3),
            "boundary_distance": round(distance, 3),
            "confidence_note": "heuristic, not a calibrated probability",
        }


class TimeToCriticalModel(Model):
    estimator = GradientBoostingRegressor

    def seconds(self, features):
        estimate = float(self.model.predict(np.array([features]))[0])
        return min(max(estimate, 0.0), float(training_data.HORIZON_TICKS))

    def predict(self, investigation, value, probability, scale=DEFAULT_SCALE):
        result = {"seconds_to_critical": None}
        if value is not None and not isinstance(value, (int, float)):
            return {**result, "not_applicable": True, "reason": NOT_NUMERIC}
        trending = investigation.get("classification") in ("ESCALATING", "PERSISTENT")
        if not trending and (probability or 0.0) < 0.5:
            return {**result, "not_applicable": True, "reason": NOT_TRENDING}
        features = features_of(investigation, value, scale)
        coverage, excess = self.coverage(features)
        return {
            **result,
            "seconds_to_critical": round(self.seconds(features), 1),
            "horizon_s": float(training_data.HORIZON_TICKS),
            "feature_coverage": round(coverage, 3),
            "out_of_range_excess": round(excess, 3),
            "confidence_note": "point estimate from a model trained on synthetic data",
        }


def train(seed=0):
    """(escalation model, time-to-critical model)"""
    features, escalates, distances, run_ids = training_data.build(training_data.simulate(seed=seed))
    training = training_data.training_rows(run_ids, seed=seed)
    timed = training & np.array([distance is not None for distance in distances])
    targets = np.array([d for d, use in zip(distances, timed) if use], dtype=float)
    return (
        EscalationModel().fit(features[training], escalates[training]),
        TimeToCriticalModel().fit(features[timed], targets),
    )


def evaluate(escalation, time_to_critical, seed=999, runs=60):
    """Quality on newly generated runs that neither model has seen."""
    features, escalates, distances, _ = training_data.build(
        training_data.simulate(runs=runs, seed=seed)
    )
    predicted = escalation.model.predict(features)
    hits = int(((predicted == 1) & (escalates == 1)).sum())
    timed = [i for i, distance in enumerate(distances) if distance is not None]
    errors = [abs(time_to_critical.seconds(features[i]) - distances[i]) for i in timed]
    return {
        "rows": len(features),
        "share_escalating": round(float(escalates.mean()), 3),
        "precision": round(hits / max(1, int(predicted.sum())), 3),
        "recall": round(hits / max(1, int(escalates.sum())), 3),
        "time_to_critical_mean_error_s": round(sum(errors) / len(errors), 2),
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(*train()), indent=2))
