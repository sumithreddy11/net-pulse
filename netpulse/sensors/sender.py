#!/usr/bin/env python3
"""One simulated sensor: sends JSON readings over UDP to the HEAD.

    python3 netpulse/sensors/sender.py <host> <HEAD IP> <port> <scenario> \\
        [interval_s] [duration_s | continuous] [run id]

SDN_NETWORK selects the sensor registry and SDN_SEED makes the readings repeatable. While it
runs, the sender follows sampling-rate and scenario commands from the runtime folder.
"""

import json
import os
import random
import socket
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from netpulse import paths
from netpulse.core.sampling_rate_control import SenderRateController
from netpulse.core.scenario_control import SenderScenarioController
from netpulse.sensors.measurements import make_measurement


def load_registry():
    sensors = json.loads(paths.config("sensors").read_text())["sensors"]
    parameters = json.loads(paths.config("head_parameters").read_text())["sensors"]
    return sensors, parameters


def find_sensor(sensors, host):
    for ip, sensor in sensors.items():
        if host in (ip, sensor["host"], "ch" + sensor["host"][1:]):
            return sensor["sensor_id"]
    raise ValueError(f"Unknown sensor: {host}")


def encode(message):
    # Fixed-width text, so the packet size does not depend on the machine's uptime.
    message["tx_monotonic_ns"] = f"{time.monotonic_ns():020d}"
    return json.dumps(message, separators=(",", ":"), allow_nan=False).encode("utf-8")


def main():
    if len(sys.argv) < 5:
        print(__doc__)
        sys.exit(2)
    host, destination, port, scenario = (
        sys.argv[1],
        sys.argv[2],
        int(sys.argv[3]),
        sys.argv[4].lower(),
    )
    interval = float(sys.argv[5]) if len(sys.argv) > 5 else 1.0
    length = sys.argv[6].lower() if len(sys.argv) > 6 else "10"
    duration = None if length == "continuous" else float(length)
    run_id = str(uuid.UUID(sys.argv[7])) if len(sys.argv) > 7 else str(uuid.uuid4())
    if not 1 <= port <= 65535:
        raise ValueError("Invalid port")
    if interval <= 0 or (duration is not None and duration <= 0):
        raise ValueError("Interval and duration must be positive")

    seed = int(os.environ.get("SDN_SEED") or random.SystemRandom().getrandbits(63))
    rng = random.Random(seed)
    sensors, parameters = load_registry()
    sensor_id = find_sensor(sensors, host)
    rate = SenderRateController(sensor_id, baseline_interval_s=interval)
    scenarios = SenderScenarioController(sensor_id, baseline_scenario=scenario)
    print(f"Sender {sensor_id}: scenario={scenario} run_id={run_id} seed={seed}", flush=True)

    started = onset = time.monotonic()
    sequence, previous = 0, None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        while duration is None or time.monotonic() - started < duration:
            current, boundary = scenarios.current()
            if (current, boundary) != previous:
                previous, onset = (current, boundary), time.monotonic()
            elapsed = time.monotonic() - onset
            message = make_measurement(
                parameters[sensor_id], sensor_id, sequence, run_id, current, rng, elapsed, boundary
            )
            if message is None:  # this scenario skips some packets on purpose
                print(f"skipped sensor={sensor_id} seq={sequence} scenario={current}", flush=True)
            else:
                try:
                    sock.sendto(encode(message), (destination, port))
                except OSError as exc:  # keep running while the network is down
                    print(f"send_error sensor={sensor_id} seq={sequence} error={exc}", flush=True)
            sequence += 1
            time.sleep(rate.current_interval())

    print(f"COMPLETE sensor={sensor_id} packets={sequence} run_id={run_id}", flush=True)


if __name__ == "__main__":
    main()
