"""Runs a NET PULSE network.

    python3 -m netpulse net10 network     terminal 1: controller and Mininet network (stays open)
    python3 -m netpulse net10 start       terminal 2: HEAD, sensors, predictions and dashboard
    python3 -m netpulse net10 status      what is running and what it reports
    python3 -m netpulse net10 scenario SENSOR-001 critical      changes what a sensor simulates
    python3 -m netpulse net10 stop        ends everything that was started for this network

The networks are net10, net50 and net100. Run one at a time: they share the dashboard port.
"""

import argparse
import json
import os
import random
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

from netpulse import paths
from netpulse.core import sampling_rate_control, scenario_control
from netpulse.extender import descriptor, pipeline
from netpulse.network import profiles, qos
from netpulse.sensors import scenario_plan, scenarios

DASHBOARD_PORT = int(os.environ.get("SDN_DASH_PORT", "15000"))
SEND_INTERVAL_S = 0.5
SERVICES = (
    "ryu-manager",
    "head_service.py",
    "sender.py",
    "prediction_worker.py",
    "app.py",
)


def fail(message):
    sys.exit(f"Error: {message}")


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def wait_until(check, timeout, message):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            fail(message)
        time.sleep(0.3)


class Runner:
    def __init__(self, name):
        os.environ["SDN_NETWORK"] = name
        self.network = profiles.NETWORKS[name]
        self.runtime = paths.runtime_dir().resolve()
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.environment = {
            "SDN_NETWORK": name,
            "SDN_RUNTIME_DIR": str(self.runtime),
            "SDN_DASH_PORT": str(DASHBOARD_PORT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
        }

    def spawn(self, log_name, command, *, inside=None, extra=None):
        """Start a background program, optionally inside a Mininet host."""
        environment = {**self.environment, **(extra or {})}
        if inside is not None:
            # Entering a host needs root; the program itself runs as the current user.
            # sudo drops the environment, so it is passed on the command line.
            settings = [f"{key}={value}" for key, value in environment.items()]
            user = [f"--reuid={os.getuid()}", f"--regid={os.getgid()}", "--clear-groups"]
            enter = ["mnexec", "-a", str(inside), "setpriv", *user]
            command = ["sudo", "-n", "env", *settings, *enter, *command]
        log_path = self.runtime / "logs" / log_name
        log_path.parent.mkdir(exist_ok=True)
        with log_path.open("a") as log:
            return subprocess.Popen(
                command,
                cwd=paths.ROOT,
                env={**os.environ, **environment},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    def script(self, relative):
        return [sys.executable, "-u", str(paths.ROOT / "netpulse" / relative)]

    def processes(self):
        """NET PULSE programs that belong to this runtime folder: {pid: script name}."""
        marker, found = f"SDN_RUNTIME_DIR={self.runtime}".encode(), {}
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                args = (proc / "cmdline").read_bytes().split(b"\0")
                names = {os.path.basename(arg).decode(errors="replace") for arg in args[:4]}
                match = names.intersection(SERVICES)
                if match and marker in (proc / "environ").read_bytes().split(b"\0"):
                    found[int(proc.name)] = match.pop()
            except OSError:
                continue
        return found

    def namespaces(self):
        """The process that holds each Mininet host open: {host: pid}."""
        wanted, found = {self.network.head_host, *self.sensor_hosts()}, {}
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                args = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            except OSError:
                continue
            host = args[-1].decode(errors="replace").removeprefix("mininet:")
            if host in wanted and args[0] == b"bash" and args[-1] != host.encode():
                found[host] = int(proc.name)
        return found

    def sensor_hosts(self):
        """{host: sensor id}, with the hosts that the Topology Extender added."""
        if self.network.name == "net10":
            return {s["host"]: s["id"] for s in descriptor.load()["sensors"]}
        registry = json.loads(paths.config("sensors").read_text())["sensors"]
        return dict(zip(self.network.hosts, sorted(s["sensor_id"] for s in registry.values())))

    def head_command(self):
        return [*self.script("head/head_service.py"), "--bind", self.network.head_ip]

    def start_head(self, namespaces):
        self.spawn("head.log", self.head_command(), inside=namespaces[self.network.head_host])

    def start_sensor(self, host, pid, scenario="normal", seed=None):
        target = [self.network.head_ip, str(profiles.HEAD_PORT)]
        self.spawn(
            f"sensors/{host}.log",
            [
                *self.script("sensors/sender.py"),
                host,
                *target,
                scenario,
                str(SEND_INTERVAL_S),
                "continuous",
                str(uuid.uuid4()),
            ],
            inside=pid,
            extra={"SDN_SEED": str(seed)} if seed is not None else None,
        )

    def controller(self):
        port = self.network.controller_port
        if listening(port):
            print(f"Controller: already listening on port {port}")
            return
        ryu = os.environ.get("RYU_MANAGER") or shutil.which("ryu-manager")
        ryu = ryu or str(Path.home() / "ryu-env/bin/ryu-manager")
        if not Path(ryu).exists():
            fail("ryu-manager not found; set RYU_MANAGER to its path (see README, Setup)")
        self.spawn(
            "controller.log",
            [
                ryu,
                "--observe-links",
                "--ofp-listen-host=127.0.0.1",
                f"--ofp-tcp-listen-port={port}",
                str(paths.ROOT / "netpulse/controller/controller.py"),
            ],
        )
        log = self.runtime / "logs/controller.log"
        wait_until(lambda: listening(port), 25, f"the controller did not start; see {log}")
        print(f"Controller: listening on port {port}")

    def start_network(self):
        if self.network.name == "net10":
            pipeline.remove_extension()
        self.controller()
        if self.network.name == "net10":
            command = [
                "sudo",
                "mn",
                f"--custom={paths.ROOT / 'netpulse/network/topology_10.py'}",
                "--topo=net10",
                f"--controller=remote,ip=127.0.0.1,port={self.network.controller_port}",
                "--switch=ovsk,protocols=OpenFlow13",
                "--mac",
            ]
        else:
            settings = [f"{key}={value}" for key, value in self.environment.items()]
            lifecycle = str(paths.ROOT / "netpulse/network/lifecycle.py")
            command = ["sudo", "env", *settings, sys.executable, lifecycle, "--start"]
        print("+", shlex.join(command), flush=True)
        os.chdir(paths.ROOT)
        os.execvp(command[0], command)

    def start_services(self):
        network = self.network
        hosts = self.namespaces()
        if len(hosts) != network.sensors + 1:
            fail(
                f"{network.name} is not up; run 'python3 -m netpulse {network.name} network' first"
            )
        if network.name != "net10":
            state = json.loads((self.runtime / "lifecycle_state.json").read_text())["status"]
            if state != "RUNNING":
                fail(f"{network.name} is {state}; wait until its terminal says RUNNING")
        if not listening(network.controller_port):
            fail("the controller is not running")
        running = set(self.processes().values())
        if "sender.py" in running:
            fail(f"the sensors are already running; use '{network.name} stop' first")
        try:
            print(f"QoS: four queues on {qos.provision(network.switches)} switch ports")
        except RuntimeError as exc:
            fail(exc)

        if "head_service.py" not in running:
            self.start_head(hosts)
            head_db = paths.head_db()
            wait_until(
                head_db.exists, 15, f"the HEAD did not start; see {self.runtime}/logs/head.log"
            )
        if "prediction_worker.py" not in running:
            self.spawn("predictions.log", self.script("prediction/prediction_worker.py"))
        if "app.py" not in running:
            if listening(DASHBOARD_PORT):
                fail(f"port {DASHBOARD_PORT} is in use; set SDN_DASH_PORT to another one")
            self.spawn("dashboard.log", self.script("dashboard/app.py"))

        self.wait_for_routes(hosts)
        self.start_sensors(hosts)
        wait_until(lambda: listening(DASHBOARD_PORT), 20, "the dashboard did not start")
        print(f"Dashboard: http://127.0.0.1:{DASHBOARD_PORT}")

    def wait_for_routes(self, hosts, timeout=60):
        """While the controller is still finding links, it holds broadcasts back. Sensors started
        during that time would queue their readings and deliver them late and out of order."""
        links = self.runtime / "topology_status.json"

        def all_links_known():
            try:
                return json.loads(links.read_text())["switch_links"] >= self.network.switch_links
            except (OSError, ValueError):
                return False

        print("Routes: waiting until the controller knows the network", flush=True)
        wait_until(all_links_known, timeout, "the controller did not find every switch link")
        # Ten at a time: every new host asks for the HEAD's address by broadcast, and a hundred of
        # them at once keep the controller busy for half a minute.
        waiting = [hosts[host] for host in self.sensor_hosts()]

        def all_reach_head():
            ping = ["ping", "-c", "1", "-W", "1", self.network.head_ip]
            tries = {
                pid: subprocess.Popen(
                    ["sudo", "-n", "mnexec", "-a", str(pid), *ping],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                for pid in waiting[:10]
            }
            for pid, ping in tries.items():
                if ping.wait() == 0:
                    waiting.remove(pid)
            return not waiting

        wait_until(all_reach_head, timeout, "the sensors cannot reach the HEAD")
        print("Routes: the sensors reach the HEAD")

    def start_sensors(self, hosts):
        """One seed makes a whole run repeatable; each sensor derives its own seed from it."""
        seed = int(os.environ.get("SDN_SEED") or random.SystemRandom().getrandbits(63))
        fraction = float(os.environ.get("SDN_FAULT_FRACTION", "0"))
        sensors = self.sensor_hosts()
        for channel in (scenario_control.CHANNEL, sampling_rate_control.CHANNEL):
            channel.clear()
        started = time.strftime("%Y%m%d_%H%M%S")
        plan = scenario_plan.write(
            self.runtime / "runs" / f"{started}.json", list(sensors.values()), seed, fraction
        )
        for number, (host, sensor_id) in enumerate(sensors.items(), 1):
            own_seed = (seed * 1000003 + number) % 2**63
            self.start_sensor(host, hosts[host], plan["assignments"][sensor_id], own_seed)
        print(f"Sensors: {len(sensors)} started (seed {seed})")

    def status(self):
        running = list(self.processes().values())
        print(f"Network {self.network.name}: {len(self.namespaces())} hosts up")
        for name in SERVICES:
            print(f"  {name:<22}{running.count(name)} running")
        try:
            head = json.loads((self.runtime / "head/head_status.json").read_text())
        except (OSError, ValueError):
            print("The HEAD has not published a status yet")
            return
        age = time.time() - head["updated_epoch"]
        states = [sensor["state"] for sensor in head["sensors"].values()]
        counts = ", ".join(f"{states.count(s)} {s}" for s in sorted(set(states)))
        print(f"Sensors as of {age:.0f} s ago: {counts}")

    def change_scenario(self, sensor_id, scenario):
        if sensor_id not in self.sensor_hosts().values():
            fail(f"{self.network.name} has no sensor {sensor_id}")
        scenario_control.issue_command(sensor_id, scenario)
        print(f"{sensor_id} was asked to simulate '{scenario}'")

    def stop(self):
        if self.network.name != "net10":
            lifecycle = str(paths.ROOT / "netpulse/network/lifecycle.py")
            self.stop_processes({"sender.py", "prediction_worker.py", "app.py"})
            result = subprocess.run(
                [sys.executable, lifecycle, "--stop"], env={**os.environ, **self.environment}
            )
            if result.returncode:
                sys.exit(result.returncode)
        self.stop_processes(set(SERVICES))
        if self.network.name == "net10":
            pipeline.remove_extension()
            if self.namespaces():
                print("Type 'exit' in the Mininet terminal to remove the network")

    def stop_processes(self, names):
        def matching():
            return [pid for pid, name in self.processes().items() if name in names]

        pids = matching()
        if not pids:
            return
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        wait_until(lambda: not matching(), 20, "some programs did not stop")
        print(f"Stopped {len(pids)} programs")


def main():
    parser = argparse.ArgumentParser(
        prog="python3 -m netpulse",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("network", choices=paths.NETWORKS)
    parser.add_argument("command", choices=["network", "start", "status", "scenario", "stop"])
    parser.add_argument("sensor", nargs="?", help="only for 'scenario', such as SENSOR-001")
    parser.add_argument("scenario", nargs="?", choices=scenarios.ALL_SCENARIOS, metavar="scenario")
    args = parser.parse_args()
    if (args.command == "scenario") != bool(args.scenario):
        parser.error(
            f"use: {args.network} scenario SENSOR-001 " + "|".join(scenarios.ALL_SCENARIOS)
        )
    runner = Runner(args.network)
    if args.command == "scenario":
        runner.change_scenario(args.sensor, args.scenario)
        return
    {
        "network": runner.start_network,
        "start": runner.start_services,
        "status": runner.status,
        "stop": runner.stop,
    }[args.command]()


if __name__ == "__main__":
    main()
