#!/usr/bin/env python3
"""Starts and stops the 50- and 100-sensor networks.

    sudo env SDN_NETWORK=net50 python3 netpulse/network/lifecycle.py --start
    env SDN_NETWORK=net50 python3 netpulse/network/lifecycle.py --stop

--start stays in the foreground until --stop is requested or Ctrl+C is pressed. Every process,
bridge and link is recorded with its identity when it is created. Cleanup compares against that
record, so it never touches anything this run did not create.
"""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from mininet.net import Mininet
from mininet.node import Host, OVSSwitch

from netpulse import paths
from netpulse.network import lifecycle_safety as safety
from netpulse.network import profiles
from netpulse.network.topology_scaled import ScaledTopology
from netpulse.network.validate_profile import validate_profile

NETWORK = profiles.current()
RUNTIME = paths.runtime_dir().resolve()
STATE = RUNTIME / "lifecycle_state.json"
STOP_REQUEST = RUNTIME / "stop.request"
OWNER_KEY = safety.OWNER_KEY


def run(*command):
    return subprocess.run(command, capture_output=True, text=True)


def ovs(*args):
    result = run("ovs-vsctl", *map(str, args))
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"OVS command failed: {args}")
    return result.stdout.strip()


def bridge_list():
    return ovs("list-br").splitlines()


def read_state():
    try:
        return json.loads(STATE.read_text())
    except FileNotFoundError:
        return None


def give_to_user(path):
    """Files made here belong to the user who called sudo, not to root."""
    if "SUDO_UID" in os.environ:
        os.chown(path, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))


def save_state(state):
    temporary = RUNTIME / f".state-{uuid.uuid4().hex}"
    with temporary.open("w") as handle:
        json.dump(state, handle, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    give_to_user(temporary)
    temporary.replace(STATE)


# Checks before the start


def is_running(state):
    try:
        safety.verify_process(state["runner_identity"])
        return True
    except (OSError, KeyError, RuntimeError):
        return False


def preflight():
    validate_profile(NETWORK.name)
    try:
        socket.create_connection(("127.0.0.1", NETWORK.controller_port), timeout=3).close()
    except OSError as exc:
        raise RuntimeError(
            f"No controller on port {NETWORK.controller_port}; start it first"
        ) from exc

    state = read_state()
    if state and state.get("status") != "STOPPED" and is_running(state):
        raise RuntimeError(f"{NETWORK.name} is already running in {RUNTIME}")
    leftovers = [name for name in bridge_list() if name in NETWORK.switches]
    if leftovers:
        commands = "; ".join(f"sudo ovs-vsctl del-br {name}" for name in leftovers)
        raise RuntimeError(f"Switches of an earlier run still exist. Remove them with: {commands}")
    STATE.unlink(missing_ok=True)
    STOP_REQUEST.unlink(missing_ok=True)
    print(f"Preflight {NETWORK.name}: PASS")


# Building the network


def create_bridge(name, dpid, owner):
    # One transaction: the bridge never exists without its owner tag.
    ovs(
        "add-br",
        name,
        "--",
        "set",
        "Bridge",
        name,
        f"external_ids:{OWNER_KEY}={owner}",
        f"other-config:datapath-id={dpid:016x}",
        "protocols=OpenFlow13",
        "fail_mode=secure",
        "--",
        "set-controller",
        name,
        f"tcp:127.0.0.1:{NETWORK.controller_port}",
    )


def build_network(topology):
    net = Mininet(topo=None, controller=None, build=False, inNamespace=False)
    for host in topology.hosts():
        info = topology.nodeInfo(host)
        net.addHost(host, cls=Host, ip=info["ip"], mac=info["mac"], inNamespace=True)
    for switch in topology.switches():
        net.addSwitch(
            switch,
            cls=OVSSwitch,
            dpid=topology.nodeInfo(switch)["dpid"],
            protocols="OpenFlow13",
            failMode="secure",
            inNamespace=False,
        )
    for src, dst, info in topology.links(withInfo=True):
        net.addLink(src, dst, port1=info["port1"], port2=info["port2"])
    net.build()
    return net


def attach_ports(net, topology):
    """Plug every link into its bridge and check that the switch used the planned port number."""
    planned = {name: {} for name in NETWORK.switches}
    for link, (src, dst, info) in zip(net.links, topology.links(withInfo=True)):
        ends = ((link.intf1, src, info["port1"]), (link.intf2, dst, info["port2"]))
        for intf, node, port in ends:
            if intf.node.name != node:
                raise RuntimeError(f"Link endpoint mismatch on {src}<->{dst}")
            if node in planned:
                planned[node][intf.name] = port
            intf.ifconfig("up")
    for name, ports in planned.items():
        command = []
        for port, number in ports.items():
            command += ["--", "add-port", name, port]
            command += ["--", "set", "Interface", port, f"ofport_request={number}"]
        ovs(*command[1:])
        if set(ovs("list-ports", name).splitlines()) != set(ports):
            raise RuntimeError(f"Unexpected ports on {name}")
        query = [word for port in ports for word in ("--", "get", "Interface", port, "ofport")]
        numbers = [int(number) for number in ovs(*query[1:]).split()]
        if numbers != list(ports.values()):
            raise RuntimeError(f"{name} did not use the planned OpenFlow port numbers")
    print(f"Switch ports: {sum(map(len, planned.values()))} attached")


def is_connected(bridge):
    controllers = ovs("get", "Bridge", bridge, "controller").strip("[]").split(",")
    return any(
        ovs("get", "Controller", uid.strip(), "is_connected") == "true"
        for uid in controllers
        if uid.strip()
    )


def wait_for_controller(timeout=25):
    deadline = time.monotonic() + timeout
    while True:
        missing = [name for name in NETWORK.switches if not is_connected(name)]
        if not missing:
            print("Controller connection: PASS")
            return
        if time.monotonic() > deadline:
            raise RuntimeError(f"Switches not connected to the controller: {missing}")
        time.sleep(1)


def unprivileged():
    """Command prefix that runs a program as the user who called sudo."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if not uid or not gid:
        return []
    return ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups"]


def start_head(net):
    log_path = RUNTIME / "logs/head.log"
    log_path.parent.mkdir(exist_ok=True)
    log_path.touch()
    give_to_user(log_path.parent)
    give_to_user(log_path)
    head = net.get(NETWORK.head_host)
    service = ROOT / "netpulse/head/head_service.py"
    environment = {
        **os.environ,
        "SDN_NETWORK": NETWORK.name,
        "SDN_RUNTIME_DIR": str(RUNTIME),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    with log_path.open("a") as log:
        process = head.popen(
            [*unprivileged(), sys.executable, str(service), "--bind", NETWORK.head_ip],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=environment,
        )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"The HEAD exited during startup; see {log_path}")
        # A separate process: the host's own shell must stay idle for the cleanup.
        sockets, _, _ = head.pexec("ss", "-H", "-lun")
        if f":{profiles.HEAD_PORT}" in sockets:
            print(f"HEAD: listening on {NETWORK.head_ip}:{profiles.HEAD_PORT}")
            return process
        time.sleep(0.25)
    process.terminate()
    raise RuntimeError(f"The HEAD did not open UDP port {profiles.HEAD_PORT}; see {log_path}")


# Cleanup


def interfaces(node):
    out, err, code = node.pexec("ip", "-j", "link", "show")
    if code:
        raise RuntimeError(f"Cannot inspect {node.name}: {err.strip()}")
    return {item["ifname"]: item["ifindex"] for item in json.loads(out) if "ifname" in item}


def link_indices(nodes, links):
    """Kernel interface numbers of both ends of every link; None where an end is gone."""
    listed = {}
    for name, _ in (end for ends in links for end in ends):
        # All switches share the root namespace, so one listing serves them all.
        key = "root" if name in NETWORK.switches else name
        if key not in listed:
            listed[key] = interfaces(nodes[name])
        if key == "root":
            listed[name] = listed[key]
    return [[listed[node].get(name) for node, name in ends] for ends in links]


def record_identities(net, state):
    nodes = {node.name: node for node in [*net.hosts, *net.switches]}
    state["node_identities"] = {name: safety.identity(node.pid) for name, node in nodes.items()}
    state["link_endpoints"] = [
        [[intf.node.name, intf.name] for intf in (link.intf1, link.intf2)] for link in net.links
    ]
    state["link_indices"] = link_indices(nodes, state["link_endpoints"])
    if not all(all(indices) for indices in state["link_indices"]):
        raise RuntimeError("Some network interfaces could not be identified")
    state["bridge_identities"] = safety.bridge_snapshot(NETWORK.switches, state["owner"])
    safety.verify_bridge_ports(state["bridge_identities"], state["link_endpoints"])


def cleanup(net, head_process, state):
    """Stop the HEAD, then remove bridges, links and hosts. Safe to repeat after an error."""
    steps = state.setdefault("cleanup_steps", {})
    nodes = {node.name: node for node in [*net.hosts, *net.switches]}

    def mark(key, value="DONE"):
        steps[key] = value
        save_state(state)

    if steps.get("head") != "DONE":
        safety.stop_head(head_process, state["head_identity"], deadline=15)
        mark("head")
        print("HEAD stopped")

    for name, node in nodes.items():
        key = f"node:{name}"
        if steps.get(key) == "STARTED" and node.shell is not None and node.shell.poll() is not None:
            node.cleanup()
            mark(key)
        if steps.get(key) != "DONE":
            safety.verify_node(state["node_identities"][name], name, os.getpid())

    found = link_indices(nodes, state["link_endpoints"])
    for index, (endpoints, present) in enumerate(zip(state["link_endpoints"], found)):
        key = f"link:{index}"
        if steps.get(key) == "DONE":
            continue
        if steps.get(key) == "STARTED" and not any(present):
            mark(key)
        elif present != state["link_indices"][index]:
            raise RuntimeError(f"Link {endpoints} changed since the start")

    safety.retire_bridges(
        state["bridge_identities"], state["owner"], steps, lambda: save_state(state)
    )
    print("Switches removed")

    for index, link in enumerate(net.links):
        key = f"link:{index}"
        if steps.get(key) == "DONE":
            continue
        # Mininet clears these references while it stops a link, so it cannot be repeated.
        if link.intf1 is None or link.intf2 is None:
            raise RuntimeError(f"Link {index} was only partly removed")
        mark(key, "STARTED")
        link.stop()
        if any(link_indices(nodes, [state["link_endpoints"][index]])[0]):
            raise RuntimeError(f"Link {index} still exists")
        mark(key)

    for name, node in nodes.items():
        key = f"node:{name}"
        if steps.get(key) == "DONE":
            continue
        saved = state["node_identities"][name]
        if steps.get(key) != "STARTED":
            safety.verify_node(saved, name, os.getpid())
            mark(key, "STARTED")
            node.unmountPrivateDirs()
            safety.signal_owned(saved, signal.SIGHUP)
        node.shell.wait(timeout=5)
        node.cleanup()
        mark(key)
    print("Hosts and links removed")


def undo_failed_start(net, head_process, owner):
    """Remove whatever a failed start had already created."""
    if head_process is not None and head_process.poll() is None:
        head_process.terminate()
        head_process.wait(timeout=15)
    for name in NETWORK.switches:
        tag = run("ovs-vsctl", "get", "Bridge", name, f"external_ids:{OWNER_KEY}")
        if tag.returncode == 0 and tag.stdout.strip().strip('"') == owner:
            ovs("del-br", name)
    for node in [*net.hosts, *net.switches] if net is not None else ():
        for intf in node.intfList():
            if intf.link:
                intf.delete()
        node.terminate()


# Commands


def start():
    if os.geteuid() != 0:
        raise RuntimeError("Starting a network needs root: use sudo")
    preflight()

    owner = f"{NETWORK.name}-{uuid.uuid4().hex[:12]}"
    state = {
        "network": NETWORK.name,
        "owner": owner,
        "runner_identity": safety.identity(os.getpid()),
        "status": "STARTING",
        "started_at": time.time(),
    }
    save_state(state)
    net = head_process = None
    try:
        for name, dpid in NETWORK.dpids.items():
            create_bridge(name, dpid, owner)
        topology = ScaledTopology(NETWORK.name)
        net = build_network(topology)
        attach_ports(net, topology)
        wait_for_controller()
        record_identities(net, state)
        head_process = start_head(net)
        state["head_identity"] = safety.identity(head_process.pid)
    except BaseException as exc:
        print(f"Start failed ({exc}); removing what was created", flush=True)
        undo_failed_start(net, head_process, owner)
        state.update(status="STOPPED", startup_error=repr(exc))
        save_state(state)
        raise

    state["status"] = "RUNNING"
    save_state(state)
    print(
        f"{NETWORK.name} RUNNING: {NETWORK.sensors} sensors, 1 HEAD, "
        f"{len(NETWORK.switches)} switches, {len(net.links)} links\n"
        "Leave this terminal open. Ctrl+C or the stop command ends the network.",
        flush=True,
    )
    while state["status"] != "STOPPED":
        wait_for_stop(state)
        state["status"] = "STOPPING"
        try:
            cleanup(net, head_process, state)
            state.update(status="STOPPED", completed_at=time.time())
        except Exception as exc:
            state.update(status="CLEANUP_INCOMPLETE", cleanup_error=str(exc))
            print(f"Cleanup incomplete: {exc}\nRequest a stop again to retry.", flush=True)
        finally:
            save_state(state)
            STOP_REQUEST.unlink(missing_ok=True)
    print(f"{NETWORK.name} stopped", flush=True)


def wait_for_stop(state):
    while True:
        try:
            time.sleep(0.5)
            if not STOP_REQUEST.exists():
                continue
            if json.loads(STOP_REQUEST.read_text()) == safety.stop_identity(state):
                return
            print("Ignoring a stop request meant for another run", flush=True)
            STOP_REQUEST.unlink()
        except KeyboardInterrupt:
            return


def stop(timeout=90):
    state = read_state()
    if state is None or state.get("status") == "STOPPED":
        print(f"{NETWORK.name} is not running")
        return
    request = safety.validated_stop_request(state, Path(__file__), NETWORK.name)
    temporary = RUNTIME / f".stop-{uuid.uuid4().hex}"
    temporary.write_text(json.dumps(request))
    temporary.replace(STOP_REQUEST)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.5)
        state = read_state()
        if state["status"] == "STOPPED":
            print(f"{NETWORK.name} stopped")
            return
        if state["status"] == "CLEANUP_INCOMPLETE" and not STOP_REQUEST.exists():
            raise RuntimeError(f"Cleanup incomplete: {state.get('cleanup_error')}")
    raise RuntimeError(f"{NETWORK.name} did not stop within {timeout} s")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preflight", action="store_true", help="only check, change nothing")
    group.add_argument("--start", action="store_true")
    group.add_argument("--stop", action="store_true")
    args = parser.parse_args()
    if NETWORK.name == "net10":
        parser.error("net10 uses Mininet's own command line; set SDN_NETWORK to net50 or net100")

    RUNTIME.mkdir(parents=True, exist_ok=True)
    try:
        preflight() if args.preflight else start() if args.start else stop()
    except RuntimeError as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
