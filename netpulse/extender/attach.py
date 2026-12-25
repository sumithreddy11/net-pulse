"""Connects new switches and hosts to a Mininet network that is already running.

Mininet cannot add nodes from outside its own process, so this uses the same building blocks it
uses itself: OVS bridges, patch ports, network namespaces and veth pairs.
"""

import re
import subprocess

CONTROLLER = "tcp:127.0.0.1:16636"
VSCTL = "sudo -n ovs-vsctl"
SHELL = "bash --norc --noediting -is mininet:"


def _output(*command):
    return subprocess.run(command, capture_output=True, text=True).stdout


def additions(old, new):
    def added(kind):
        known = {item["id"] for item in old[kind]}
        return [item for item in new[kind] if item["id"] not in known]

    return {"switches": added("switches"), "sensors": added("sensors")}


def live_switches():
    """{name: passive listening port or None}, in numeric order."""
    names = re.findall(r"^cs\d+$", _output("sudo", "-n", "ovs-vsctl", "list-br"), re.M)
    ports = {}
    for name in sorted(names, key=lambda name: int(name[2:])):
        targets = _output("sudo", "-n", "ovs-vsctl", "get-controller", name)
        match = re.search(r"ptcp:(\d+)", targets)
        ports[name] = int(match.group(1)) if match else None
    return ports


def shell_pid(host):
    pids = _output("pgrep", "-xf", SHELL + host).split()
    return pids[0] if pids else None


def switch_commands(switches):
    """New switches continue the chain at the highest-numbered existing one."""
    live = live_switches()
    listen = max((port for port in live.values() if port), default=6653)
    previous = list(live)[-1] if live else None
    commands = []
    for switch in switches:
        name, listen = switch["id"], listen + 1
        commands.append(
            f"{VSCTL} add-br {name} "
            f"-- set bridge {name} protocols=OpenFlow13 fail-mode=secure "
            f"other_config:datapath-id={int(name[2:]):016x} "
            f"-- set-controller {name} {CONTROLLER} ptcp:{listen}"
        )
        if previous:
            here, there = f"patch-{previous}-{name}", f"patch-{name}-{previous}"
            commands.append(
                f"{VSCTL} add-port {previous} {here} "
                f"-- set interface {here} type=patch options:peer={there} "
                f"-- add-port {name} {there} "
                f"-- set interface {there} type=patch options:peer={here}"
            )
        previous = name
    return commands


def host_commands(sensor, anchor):
    host, port = sensor["host"], f"{sensor['host']}-sw"
    pid, outside = f"${host}_pid", f"sudo -n mnexec -a {anchor}"
    inside = f"sudo -n mnexec -a {pid}"
    return [
        # The open pipe keeps the shell from reading end-of-file and exiting at once.
        f"{outside} unshare --net -- {SHELL}{host} "
        "< <(exec tail -f /dev/null 2>/dev/null) > /dev/null 2>&1 & disown",
        f"for _ in $(seq 50); do {host}_pid=$(pgrep -xf '{SHELL}{host}') && break; "
        f'sleep 0.1; done; [ -n "{pid}" ]',
        f"{outside} ip link add {host}-eth0 address 00:00:00:00:00:{int(host[2:]):02x} "
        f"type veth peer name {port}",
        f"{outside} ip link set {host}-eth0 netns {pid}",
        f"{inside} ip addr add {sensor['ip']}/24 dev {host}-eth0",
        f"{inside} ip link set {host}-eth0 up",
        f"{inside} ip link set lo up",
        f"{VSCTL} add-port {sensor['switch']} {port}",
        f"{outside} ip link set {port} up",
    ]


def plan(old, new):
    """(shell commands, added switches and sensors). Reads the live network, changes nothing."""
    anchor = shell_pid("c0")
    if anchor is None:
        raise RuntimeError("the 10-sensor Mininet network is not running")
    added = additions(old, new)
    commands = switch_commands(added["switches"])
    for sensor in added["sensors"]:
        commands += host_commands(sensor, anchor)
    return commands, added


def run(commands):
    result = subprocess.run(
        ["bash", "-c", "set -e\n" + "\n".join(commands)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError(f"a command failed: {result.stderr.strip()[-2000:]}")
    return f"{len(commands)} commands executed"


def detach(old, new):
    added = additions(old, new)
    for sensor in added["sensors"]:
        pid = shell_pid(sensor["host"])
        if pid:  # its end of the link disappears with the namespace
            subprocess.run(["sudo", "-n", "kill", "-HUP", pid])
        subprocess.run(
            ["sudo", "-n", "ovs-vsctl", "--if-exists", "del-port", f"{sensor['host']}-sw"]
        )
    live = live_switches()
    names = [switch["id"] for switch in added["switches"]]
    for previous, name in zip([None, *live], live):
        if name in names:
            subprocess.run(["sudo", "-n", "ovs-vsctl", "--if-exists", "del-br", name])
            patch = f"patch-{previous}-{name}"
            subprocess.run(["sudo", "-n", "ovs-vsctl", "--if-exists", "del-port", patch])
