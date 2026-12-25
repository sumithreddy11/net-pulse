"""Reads the predictions file. Standard library only, so the HEAD can use it safely."""

import time

from netpulse import paths
from netpulse.core.files import read_json

MAX_PREDICTION_AGE_S = 5.0
CONFIDENCE_FLOOR = 0.5


def predictions_path():
    return paths.runtime_dir() / "escalation_predictions.json"


def read_predictions(max_age_s=MAX_PREDICTION_AGE_S):
    """{sensor id: prediction} without outdated entries; {} if there is no usable file."""
    entries = (read_json(predictions_path()) or {}).get("predictions", {})
    now = time.time()
    return {
        sensor_id: {**entry, "age_s": round(now - entry["ts"], 3), "stale": False}
        for sensor_id, entry in entries.items()
        if now - entry.get("ts", 0) <= max_age_s
    }


def extract_confidence(prediction):
    """How far to trust this prediction (0.5 to 1.0) when choosing a sampling rate.

    This is not the escalation probability. A missing, outdated or unfamiliar prediction gives
    1.0, meaning the rules alone decide: losing the model must never slow down sampling.
    """
    if prediction is None or prediction.get("stale") or prediction.get("not_applicable"):
        return 1.0
    coverage, distance = prediction.get("feature_coverage"), prediction.get("boundary_distance")
    if coverage is None or distance is None or coverage < 1.0:
        return 1.0
    return max(CONFIDENCE_FLOOR, min(1.0, 0.5 + 0.5 * distance))
