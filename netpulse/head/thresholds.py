"""Turns one reading into a decision, using the limits in head_parameters.json."""

import math


def evaluate(profile, value):
    """(decision, reason) for a value: NORMAL, WARNING, CRITICAL or INVALID_DATA."""
    if profile["type"] == "numeric":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "INVALID_DATA", "Measurement must be numeric"
        if not math.isfinite(value):
            return "INVALID_DATA", "Non-finite measurement"
        limits = (
            ("critical_min", "CRITICAL", "Below critical minimum"),
            ("critical_max", "CRITICAL", "Above critical maximum"),
            ("warning_min", "WARNING", "Below warning minimum"),
            ("warning_max", "WARNING", "Above warning maximum"),
        )
        for name, decision, reason in limits:
            limit = profile.get(name)
            if limit is None:
                continue
            if value <= limit if name.endswith("_min") else value >= limit:
                return decision, reason
        return "NORMAL", "Within configured simulation thresholds"

    if profile["type"] == "categorical":
        if not isinstance(value, str) or value not in profile["allowed_states"]:
            return "INVALID_DATA", "Unknown categorical state"
        if value in profile["critical_states"]:
            return "CRITICAL", "Configured critical state"
        if value in profile["warning_states"]:
            return "WARNING", "Configured warning state"
        return "NORMAL", "Configured normal state"

    return "INVALID_DATA", "Unsupported parameter type"
