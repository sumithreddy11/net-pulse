"""Orders sensors by urgency for the dashboard. It informs people and never controls anything."""

# A high prediction without any supporting trend is not trusted beyond this.
UNSUPPORTED_RISK_CAP = 0.3


def predicted_risk(prediction, investigation):
    """Escalation probability, or 0 when the prediction is missing, stale or not applicable."""
    if prediction is None or prediction.get("stale") or prediction.get("not_applicable"):
        return 0.0
    probability = prediction.get("escalation_probability")
    if probability is None:
        return 0.0
    trend = investigation or {}
    supported = any(trend.get(key) for key in ("duration_s", "recurrence_count", "slope"))
    return probability if supported else min(probability, UNSUPPORTED_RISK_CAP)


def rank(investigations, predictions):
    """{sensor id: position}; confirmed faults always come before anything predicted."""

    def urgency(item):
        sensor_id, investigation = item
        confirmed = bool(investigation and investigation.get("is_fault"))
        return (not confirmed, -predicted_risk(predictions.get(sensor_id), investigation))

    ordered = sorted(investigations.items(), key=urgency)
    return {sensor_id: position for position, (sensor_id, _) in enumerate(ordered)}
