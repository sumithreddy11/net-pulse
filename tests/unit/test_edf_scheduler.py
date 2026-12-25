import unittest

from netpulse.controller.edf_scheduler import EDFScheduler, PollTarget


class SchedulerTest(unittest.TestCase):
    def test_nothing_is_polled_before_its_deadline(self):
        scheduler = EDFScheduler([PollTarget("a", "NORMAL", 5, 100)], budget=4)
        self.assertEqual(scheduler.tick(104), [])
        self.assertEqual(scheduler.tick(105), ["a"])
        self.assertEqual(scheduler.tick(106), [])

    def test_critical_switches_come_first(self):
        late = PollTarget("late", "NORMAL", 5, 0)
        critical = PollTarget("critical", "SAFETY_CRITICAL", 1, 99)
        self.assertEqual(EDFScheduler([late, critical], budget=2).tick(100), ["critical", "late"])

    def test_lower_tiers_are_not_starved(self):
        targets = [PollTarget(f"c{i}", "SAFETY_CRITICAL", 1) for i in range(5)]
        targets.append(PollTarget("normal", "NORMAL", 5))
        scheduler = EDFScheduler(targets, budget=2)
        polled = [name for now in range(100, 110) for name in scheduler.tick(now)]
        self.assertIn("normal", polled)
        self.assertEqual(set(polled), {target.id for target in targets})

    def test_most_overdue_first_within_a_tier(self):
        targets = [PollTarget("a", "HIGH", 3, 50), PollTarget("b", "HIGH", 3, 40)]
        self.assertEqual(EDFScheduler(targets, budget=1).tick(100), ["b"])
