"""Tells a running sensor how often to send. Fast sampling always ends by itself."""

import time

from netpulse.core.command_channel import CommandChannel

BASELINE_INTERVAL_S = 0.5
ALLOWED_INTERVALS_S = (0.5, 0.1, 0.05, 0.02, 0.01)
MAX_BURST_S = 15.0

CHANNEL = CommandChannel("sampling")
read_command = CHANNEL.command
read_ack = CHANNEL.acknowledgement


def issue_command(sensor_id, interval_s, ttl_s=MAX_BURST_S, reason="", prediction_id=None):
    if interval_s not in ALLOWED_INTERVALS_S:
        raise ValueError(f"interval_s must be one of {ALLOWED_INTERVALS_S}")
    return CHANNEL.issue(
        sensor_id,
        interval_s=interval_s,
        expires_at=time.time() + ttl_s,
        reason=reason,
        prediction_id=prediction_id,
    )


class SenderRateController:
    """The sensor's side. An expired command means: back to the normal interval."""

    def __init__(self, sensor_id, baseline_interval_s=BASELINE_INTERVAL_S, check_interval_s=0.2):
        self.sensor_id = sensor_id
        self.baseline_interval_s = baseline_interval_s
        self.check_interval_s = check_interval_s  # do not read a file for every packet
        self._last_check = 0.0
        self._applied_version = 0
        self._interval = baseline_interval_s

    def current_interval(self):
        now = time.monotonic()
        if now - self._last_check < self.check_interval_s:
            return self._interval
        self._last_check = now
        command = CHANNEL.command(self.sensor_id)
        if command is None:
            return self._interval
        if time.time() >= command.get("expires_at", 0):
            self._interval = self.baseline_interval_s
            return self._interval
        interval = command.get("interval_s")
        if command.get("version", 0) > self._applied_version and interval in ALLOWED_INTERVALS_S:
            self._applied_version = command["version"]
            self._interval = interval
            CHANNEL.acknowledge(
                command, effective_interval_s=interval, prediction_id=command.get("prediction_id")
            )
        return self._interval
