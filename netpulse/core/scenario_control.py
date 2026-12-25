"""Tells a running sensor what to simulate. A scenario stays until the next command."""

import time

from netpulse.core.command_channel import CommandChannel
from netpulse.sensors.scenarios import ALL_SCENARIOS

CHANNEL = CommandChannel("scenario")
read_ack = CHANNEL.acknowledgement


def issue_command(sensor_id, scenario, reason="", params=None):
    if scenario not in ALL_SCENARIOS:
        raise ValueError(f"scenario must be one of {', '.join(ALL_SCENARIOS)}")
    return CHANNEL.issue(sensor_id, scenario=scenario, reason=reason, params=params or {})


class SenderScenarioController:
    def __init__(self, sensor_id, baseline_scenario="normal", check_interval_s=0.2):
        self.sensor_id = sensor_id
        self.check_interval_s = check_interval_s
        self._last_check = 0.0
        self._applied_version = 0
        self._scenario, self._params = baseline_scenario, {}

    def current(self):
        """(scenario, parameters)"""
        now = time.monotonic()
        if now - self._last_check >= self.check_interval_s:
            self._last_check = now
            command = CHANNEL.command(self.sensor_id) or {}
            scenario = command.get("scenario")
            if command.get("version", 0) > self._applied_version and scenario in ALL_SCENARIOS:
                self._applied_version = command["version"]
                self._scenario, self._params = scenario, command.get("params") or {}
                CHANNEL.acknowledge(command, effective_scenario=scenario)
        return self._scenario, self._params
