"""Decides which sensors in trouble are sampled faster, and for how long.

Fast sampling is limited in three ways: a sensor has to look risky twice in a row, only a small
share of all sensors may be fast at the same time, and every burst ends after MAX_BURST_S. If
there is no free place, a sensor with a higher risk takes over the place of the weakest one.
Network congestion can only prevent faster sampling and never causes it.
"""

import collections
import time

from netpulse.core import sampling_rate_control as control

BASELINE = control.BASELINE_INTERVAL_S
CONFIRMATIONS = 2
COOLDOWN_S = 5.0
MAX_SHARE = {0.01: 0.08, 0.02: 0.15, 0.05: 0.25}  # interval: share of all sensors

RISK_THRESHOLD = 0.5
STRONG_RISK = 0.75
FASTEST_RISK = 0.6  # together with an ESCALATING trend

# The threshold rises if most bursts turn out to be unnecessary, but only within these limits.
RISK_THRESHOLD_MAX = 0.65
THRESHOLD_STEP = 0.02
TUNING_WINDOW, TUNING_EVERY = 30, 20  # bursts
TOO_FEW_JUSTIFIED, MOSTLY_JUSTIFIED = 0.4, 0.85


class SensorState:
    def __init__(self, sensor_id):
        self.sensor_id = sensor_id
        self.interval = BASELINE
        self.since = 0.0
        self.cooldown_until = 0.0
        self.risky = self.calm = 0  # evaluations in a row
        self.risk = 0.0
        self.justified = False  # strong evidence appeared during this burst

    def is_fast(self, now):
        return self.interval != BASELINE and now - self.since < control.MAX_BURST_S


class SamplingRateDecider:
    def __init__(self):
        self.states = {}
        self.threshold = RISK_THRESHOLD
        self.outcomes = collections.deque(maxlen=TUNING_WINDOW)
        self.untuned = 0
        self.changes = collections.deque(maxlen=5)

    def evaluate(
        self,
        sensor_id,
        risk,
        classification,
        confidence,
        congestion,
        now=None,
        total_sensors=None,
        prediction_id=None,
    ):
        """Returns {"sensor_id", "interval", "action", "reason"} and sends a command if needed."""
        now = now if now is not None else time.time()
        state = self.states.setdefault(sensor_id, SensorState(sensor_id))
        risk *= confidence
        wanted = self.wanted_interval(risk, classification)
        if wanted < BASELINE:
            state.risky, state.calm = state.risky + 1, 0
        else:
            state.risky, state.calm = 0, state.calm + 1

        if state.interval == BASELINE:
            if now < state.cooldown_until:
                return self.unchanged(state, "cooldown")
            if state.risky < CONFIRMATIONS:
                return self.unchanged(state, "baseline")
            if congestion > 0.8:
                return self.unchanged(state, "congestion")
            return self.speed_up(state, wanted, risk, now, total_sensors, prediction_id)

        if classification in ("ESCALATING", "PERSISTENT") or risk >= STRONG_RISK:
            state.justified = True
        if now - state.since >= control.MAX_BURST_S:
            return self.slow_down(state, now, "burst_ended", prediction_id)
        if state.calm >= CONFIRMATIONS:
            return self.slow_down(state, now, "risk_subsided", prediction_id)
        if wanted in (state.interval, BASELINE):
            return self.unchanged(state, "holding")
        return self.speed_up(state, wanted, risk, now, total_sensors, prediction_id)

    def wanted_interval(self, risk, classification):
        if classification == "ESCALATING" and risk >= FASTEST_RISK:
            return 0.01
        if risk >= self.threshold:
            return 0.02 if risk >= STRONG_RISK else 0.05
        return BASELINE

    def unchanged(self, state, reason):
        return {
            "sensor_id": state.sensor_id,
            "interval": state.interval,
            "action": "no_change",
            "reason": reason,
        }

    def speed_up(self, state, interval, risk, now, total_sensors, prediction_id):
        places = max(1, round(MAX_SHARE[interval] * (total_sensors or len(self.states))))
        others = [
            other
            for other in self.states.values()
            if other is not state and other.interval == interval and other.is_fast(now)
        ]
        if len(others) >= places:
            weakest = min(others, key=lambda other: other.risk)
            if risk <= weakest.risk:
                return self.unchanged(state, "no_free_place")
            self.slow_down(weakest, now, "replaced_by_higher_risk")
        control.issue_command(
            state.sensor_id, interval, reason="risk_escalation", prediction_id=prediction_id
        )
        state.interval, state.since, state.risk = interval, now, risk
        return {
            "sensor_id": state.sensor_id,
            "interval": interval,
            "action": "escalated",
            "reason": "risk_escalation",
        }

    def slow_down(self, state, now, reason, prediction_id=None):
        control.issue_command(state.sensor_id, BASELINE, reason=reason, prediction_id=prediction_id)
        self.record_outcome(state.justified, now)
        state.interval, state.since, state.justified = BASELINE, now, False
        state.cooldown_until = now + COOLDOWN_S
        return {
            "sensor_id": state.sensor_id,
            "interval": BASELINE,
            "action": "reverted",
            "reason": reason,
        }

    def record_outcome(self, justified, now):
        self.outcomes.append(justified)
        self.untuned += 1
        if self.untuned < TUNING_EVERY:
            return
        self.untuned = 0
        rate, old = sum(self.outcomes) / len(self.outcomes), self.threshold
        if rate < TOO_FEW_JUSTIFIED:
            self.threshold = min(RISK_THRESHOLD_MAX, round(old + THRESHOLD_STEP, 3))
        elif rate > MOSTLY_JUSTIFIED:
            self.threshold = max(RISK_THRESHOLD, round(old - THRESHOLD_STEP, 3))
        if self.threshold != old:
            self.changes.append(
                {
                    "ts": now,
                    "old_threshold": old,
                    "new_threshold": self.threshold,
                    "justified_rate": round(rate, 3),
                }
            )

    def tuning_snapshot(self):
        rate = sum(self.outcomes) / len(self.outcomes) if self.outcomes else None
        return {
            "escalate_risk_threshold": self.threshold,
            "default_threshold": RISK_THRESHOLD,
            "ceiling": RISK_THRESHOLD_MAX,
            "recent_justified_rate": round(rate, 3) if rate is not None else None,
            "n_outcomes_in_window": len(self.outcomes),
            "recent_tuning_events": list(self.changes),
        }
