"""Judges sensors that measure several things at once, such as vibration on two axes.

A safety-critical channel can name a second channel that has to agree. If that one still reads
normal, the result is UNCONFIRMED_CRITICAL: visible, but one broken probe raises no alarm.
"""

from netpulse.head.thresholds import evaluate

WORST_FIRST = [
    "SENSOR_FAULT_STUCK",
    "SENSOR_FAULT_IMPLAUSIBLE_RATE",
    "SENSOR_FAULT_CHATTER",
    "INVALID_DATA",
    "CRITICAL",
    "UNCONFIRMED_CRITICAL",
    "WARNING",
    "NORMAL",
]


def pick_worst(channels):
    """(channel, decision) that needs the most attention; the channel is None if all are fine."""
    name = min(channels, key=lambda name: WORST_FIRST.index(channels[name]["decision"]))
    decision = channels[name]["decision"]
    return (None if decision == "NORMAL" else name), decision


def evaluate_multi(sensor, readings):
    """readings: {channel: value}. A missing channel counts as invalid data."""
    results = {}
    for name, profile in sensor["channels"].items():
        decision, reason = "INVALID_DATA", "Channel missing from the message"
        if name in readings:
            decision, reason = evaluate(profile, readings[name])
        results[name] = {
            "decision": decision,
            "reason": reason,
            "priority": profile.get("priority", "NORMAL"),
        }

    first_look = {name: result["decision"] for name, result in results.items()}
    confirmations = []
    for name, profile in sensor["channels"].items():
        pair = (profile.get("dual_check") or {}).get("pair")
        if pair is None or first_look[name] != "CRITICAL":
            continue
        agrees = first_look.get(pair) in ("CRITICAL", "WARNING")
        confirmations.append({"channel": name, "pair": pair, "corroborated": agrees})
        if not agrees:
            results[name]["decision"] = "UNCONFIRMED_CRITICAL"
            results[name]["reason"] = (
                f"CRITICAL on {name} is not confirmed by {pair} "
                f"(reads {first_look.get(pair, 'nothing')})"
            )

    worst_channel, decision = pick_worst(results)
    return {
        "channels": results,
        "decision": decision,
        "worst_channel": worst_channel,
        "confirmations": confirmations,
    }
