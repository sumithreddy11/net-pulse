"""Builds the JSON message for one simulated reading."""

import hashlib
import time

from netpulse.sensors import scenarios

NOISE_FACTOR = 4  # noise in multiples of stuck_eps, so a healthy sensor never looks stuck


def configured(profile, *names):
    for name in names:
        if name in profile:
            return profile[name]
    raise KeyError(f"no {' or '.join(names)} in the sensor's profile")


def category(profile, sensor_id, scenario):
    """One of the configured states, always the same one for the same sensor."""
    if scenario == "critical":
        states = profile.get("critical_values") or [profile.get("critical_value")]
    else:
        states = profile.get("normal_values") or [profile.get("baseline")]
    digest = int(hashlib.sha256(sensor_id.encode()).hexdigest(), 16)
    return states[digest % len(states)] or "UNKNOWN"


def number(profile, scenario, sequence, elapsed_s, rng, boundary):
    if scenario in scenarios.BOUNDARY_SCENARIOS:
        beyond_limit = scenario == "boundary_just_above_warning"
        return scenarios.boundary_value(profile, beyond_limit, elapsed_s, **boundary)
    if scenario == "stuck":
        return profile["baseline"]

    if scenario == "warning":
        value = configured(profile, "warning_value", "warning_max")
    elif scenario == "critical":
        value = configured(profile, "critical_value", "critical_max")
    elif scenario == "drift":
        value = scenarios.drift_value(profile, elapsed_s)
    else:
        value = profile["baseline"]
        excursion = sequence % scenarios.EXCURSION_PERIOD < scenarios.EXCURSION_LENGTH
        if scenario == "benign_transition" and excursion:
            value *= 1.15
    noise = (profile.get("plausibility") or {}).get("stuck_eps", 0.05) * NOISE_FACTOR
    return value + rng.gauss(0, noise)


def make_measurement(
    profile, sensor_id, sequence, run_id, scenario, rng, elapsed_s=0.0, boundary=None
):
    """The message, or None when the scenario leaves this packet out.

    boundary: offset_frac, ramp_s and reverse for the two boundary scenarios.
    """
    if scenario not in scenarios.ALL_SCENARIOS:
        raise ValueError(f"Unsupported scenario {scenario!r}")
    if scenarios.is_silent(scenario, sequence, elapsed_s, rng):
        return None
    if scenario == "invalid":
        value = "INVALID_SIMULATED_VALUE"
    elif profile.get("type") == "categorical":
        value = category(profile, sensor_id, scenario)
    else:
        value = number(profile, scenario, sequence, elapsed_s, rng, boundary or {})
    return {
        "version": 1,
        "sensor_id": sensor_id,
        "run_id": run_id,
        "sequence": sequence,
        "timestamp": time.time(),
        "parameter": profile["parameter"],
        "value": value,
        "unit": profile["unit"],
        "scenario": scenario,
    }
