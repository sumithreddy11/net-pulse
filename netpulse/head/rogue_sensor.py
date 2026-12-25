"""Recognises devices that keep sending although they are not registered.

One rejected packet can be a sensor with an old configuration. Several from the same address in
a short time are reported as a security event.
"""

import time
from collections import deque

ROGUE_REASONS = (
    "Unregistered source IP",
    "Sensor identity/source IP mismatch",
    "Sensor registry mismatch",
)


class RogueTracker:
    def __init__(self, window_s=30.0, threshold=3, maxlen=64):
        self.window_s, self.threshold, self.maxlen = window_s, threshold, maxlen
        self._attempts = {}

    def record_attempt(self, source_ip, now=None):
        """(suspicious, number of attempts within the window)"""
        now = now if now is not None else time.time()
        attempts = self._attempts.setdefault(source_ip, deque(maxlen=self.maxlen))
        attempts.append(now)
        while now - attempts[0] > self.window_s:
            attempts.popleft()
        return len(attempts) >= self.threshold, len(attempts)
