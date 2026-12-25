"""Decides which switches to poll when there are more due than one round allows.

Earliest deadline first, tier by tier: switches that carry safety-critical sensors come before
the others. Ordering by deadline alone would let a long-neglected switch overtake a critical
one. Each lower tier with due work still keeps one slot, so none of them is starved.
"""

from dataclasses import dataclass

TIERS = ("SAFETY_CRITICAL", "HIGH", "NORMAL")
RESERVED_SLOTS = 1


@dataclass
class PollTarget:
    id: str
    sensor_class: str
    deadline_s: float
    last_polled_at: float = 0.0

    def time_to_deadline(self, now):
        """Negative once the deadline is missed."""
        return self.last_polled_at + self.deadline_s - now


class EDFScheduler:
    def __init__(self, targets, budget):
        self.targets = targets
        self.budget = budget

    def tick(self, now):
        """Ids of the targets to poll now, at most `budget`; they are marked as polled."""
        due = {
            tier: [
                target
                for target in self.targets
                if target.sensor_class == tier and target.time_to_deadline(now) <= 0
            ]
            for tier in TIERS
        }
        chosen = []
        for index, tier in enumerate(TIERS):
            reserved = RESERVED_SLOTS * sum(bool(due[lower]) for lower in TIERS[index + 1 :])
            slots = max(0, self.budget - len(chosen) - reserved)
            chosen += sorted(due[tier], key=lambda t: t.time_to_deadline(now))[:slots]
        for target in chosen:
            target.last_polled_at = now
        return [target.id for target in chosen]
