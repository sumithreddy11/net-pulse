"""Four bandwidth classes on every switch port, so critical readings survive congestion.

The queue numbers match QUEUES in controller/forwarding.py. All ports share one OVS QoS record;
the kernel still schedules each port on its own.
"""

import json
import subprocess

LINK_RATE = 100_000_000
QUEUES = {  # number: (guaranteed, maximum) in bit/s
    0: (25_000_000, 100_000_000),  # CRITICAL
    1: (15_000_000, 70_000_000),  # HIGH
    2: (10_000_000, 50_000_000),  # STANDARD
    3: (5_000_000, 30_000_000),  # ROUTINE
}
TAG = "external_ids:netpulse=sensor-queues"


def _vsctl(*args):
    result = subprocess.run(
        ["sudo", "-n", "ovs-vsctl", *args], capture_output=True, text=True, timeout=60
    )
    if result.returncode:
        raise RuntimeError(f"QoS setup failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _qos_record():
    found = _vsctl("--bare", "--columns=_uuid", "find", "qos", TAG).split()
    if found:
        return found[0]
    command = [
        "--id=@qos",
        "create",
        "qos",
        "type=linux-htb",
        TAG,
        f"other-config:max-rate={LINK_RATE}",
        "queues=" + ",".join(f"{number}=@q{number}" for number in QUEUES),
    ]
    for number, (low, high) in QUEUES.items():
        command += [
            "--",
            f"--id=@q{number}",
            "create",
            "queue",
            f"other-config:min-rate={low}",
            f"other-config:max-rate={high}",
        ]
    return _vsctl(*command).split()[0]


def provision(bridges):
    """Attach the queues to every port of the bridges and verify it. Returns the port count."""
    ports = [port for bridge in bridges for port in _vsctl("list-ports", bridge).split()]
    if not ports:
        raise RuntimeError("QoS setup failed: the switches have no ports yet")
    record = _qos_record()
    command = []
    for port in ports:
        command += ["--", "set", "port", port, f"qos={record}"]
    _vsctl(*command[1:])

    rows = json.loads(_vsctl("--format=json", "--columns=name,qos", "list", "port"))["data"]
    attached = {name for name, qos in rows if qos == ["uuid", record]}
    missing = set(ports) - attached
    if missing:
        raise RuntimeError(f"QoS setup failed: no queues on {sorted(missing)}")
    return len(ports)
