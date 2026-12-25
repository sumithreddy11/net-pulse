"""What a simulated sensor can do. Times count from the start of the scenario, not in packets,
because a sensor in trouble is sampled faster and would otherwise also fail faster.
"""

BASIC_SCENARIOS = ("normal", "warning", "critical", "invalid")
FAULT_SCENARIOS = ("stuck", "drift", "intermittent", "benign_transition")
BOUNDARY_SCENARIOS = ("boundary_just_below_warning", "boundary_just_above_warning")
OUTAGE_SCENARIOS = ("sensor_restart", "firmware_update")
ALL_SCENARIOS = BASIC_SCENARIOS + FAULT_SCENARIOS + BOUNDARY_SCENARIOS + OUTAGE_SCENARIOS

DRIFT_TO_LIMIT_S = 45.0
DROP_PROBABILITY = 0.3
RESTART_PERIOD, RESTART_LENGTH = 200, 15  # packets
EXCURSION_PERIOD, EXCURSION_LENGTH = 50, 5  # packets
UPDATE_START_S, UPDATE_LENGTH_S = 5.0, 8.0


def is_silent(scenario, sequence, elapsed_s, rng):
    """Whether this packet is left out on purpose. The sequence number still advances, so the
    HEAD sees a real gap."""
    if scenario == "intermittent":
        return rng.random() < DROP_PROBABILITY
    if scenario == "sensor_restart":
        return sequence % RESTART_PERIOD < RESTART_LENGTH
    if scenario == "firmware_update":
        return UPDATE_START_S <= elapsed_s < UPDATE_START_S + UPDATE_LENGTH_S
    return False


def drift_value(profile, elapsed_s):
    """A slow walk that reaches the sensor's own limit after DRIFT_TO_LIMIT_S."""
    names = ("warning_max", "critical_max", "warning_min", "critical_min")
    limit = next((profile[name] for name in names if profile.get(name) is not None), None)
    baseline = profile["baseline"]
    rate = baseline * 0.002 if limit is None else (limit - baseline) / DRIFT_TO_LIMIT_S
    return baseline + rate * elapsed_s


def boundary_value(profile, beyond_limit, elapsed_s, offset_frac=0.02, ramp_s=0.0, reverse=False):
    """A value slightly on one side of the warning limit, approached over ramp_s seconds.

    The ramp starts at the sensor's normal value: a sudden jump would be reported as an
    implausible rate of change. `reverse` ramps back to normal.
    """
    baseline = profile["baseline"]
    low, high = profile.get("warning_min"), profile.get("warning_max")
    limit = next((v for v in (high, low, profile.get("warning_value")) if v is not None), None)
    if limit is None:
        raise KeyError("this sensor has no warning limit")
    span = high - low if None not in (low, high) else abs(baseline - limit)
    margin = span * offset_frac or 0.01
    alert_is_above = high is not None or low is None
    target = limit + margin if beyond_limit == alert_is_above else limit - margin
    progress = min(1.0, max(0.0, elapsed_s / ramp_s)) if ramp_s > 0 else 1.0
    if reverse and ramp_s > 0:
        progress = 1.0 - progress
    return baseline + progress * (target - baseline)
