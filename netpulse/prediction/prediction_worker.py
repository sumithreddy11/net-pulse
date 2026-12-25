#!/usr/bin/env python3
"""Background process that scores every sensor once a second.

It reads the HEAD's status file and writes escalation_predictions.json. Running apart from the
HEAD means that the HEAD needs no machine-learning packages and never waits for a model.
"""

import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from netpulse.core.adaptive_core import head_status_path
from netpulse.core.files import read_json, write_json
from netpulse.core.prediction_reader import predictions_path
from netpulse.prediction import models

INTERVAL_S = 1.0
ALREADY_CRITICAL = "the reading is already critical"
FAULTY = "the sensor is faulty, so its readings say nothing about the hazard"


def predict_all(sensors, escalation, time_to_critical, scales):
    predictions = {}
    for sensor_id, sensor in sensors.items():
        investigation = sensor.get("investigation")
        if investigation is None:
            continue
        decision = sensor.get("latest_decision") or ""
        if decision == "CRITICAL" or decision.startswith("SENSOR_FAULT_"):
            reason = ALREADY_CRITICAL if decision == "CRITICAL" else FAULTY
            nothing = {"ts": time.time(), "not_applicable": True, "reason": reason}
            predictions[sensor_id] = {**nothing, "time_to_critical": nothing}
            continue
        value, scale = sensor.get("value"), scales.get(sensor_id, models.DEFAULT_SCALE)
        prediction = escalation.predict(investigation, value, scale)
        prediction["time_to_critical"] = time_to_critical.predict(
            investigation, value, prediction["escalation_probability"], scale
        )
        # The id follows this prediction into any sampling-rate command it influences.
        prediction.update(ts=time.time(), sensor_id=sensor_id, prediction_id=str(uuid.uuid4()))
        predictions[sensor_id] = prediction
    return predictions


def main():
    trained = models.train()
    print("Prediction models trained", flush=True)
    while True:
        # Read each time: the Topology Extender can add sensors to a running network.
        sensors = (read_json(head_status_path()) or {}).get("sensors", {})
        predictions = predict_all(sensors, *trained, models.sensor_scales())
        write_json(predictions_path(), {"updated_epoch": time.time(), "predictions": predictions})
        time.sleep(INTERVAL_S)


if __name__ == "__main__":
    main()
