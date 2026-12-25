"""Adds switches and sensors to the running 10-sensor network from the dashboard.

plan_extension() only reads: it chooses where new sensors go and lists the commands that would
be run. apply_extension() carries out such a plan. The extended configuration is kept in the
runtime folder, so the files in config/ always describe the original network.
"""

import json
import os
import signal
import time

from netpulse import paths
from netpulse.extender import attach, catalog, descriptor, planner
from netpulse.network import qos


def plan_extension(add_switches=0, add_sensors=None):
    """add_sensors: {sensor type: count}. Changes nothing."""
    from netpulse.launcher import Runner

    add_sensors = add_sensors or {}
    old, types = descriptor.load(), catalog.load()
    new, placements = planner.extend(old, add_switches, add_sensors, types)
    commands, added = attach.plan(old, new)
    return {
        "old_descriptor": old,
        "new_descriptor": new,
        "placements": [
            {"sensor_id": sensor_id, "sensor_type": kind, "switch": switch}
            for sensor_id, kind, switch in placements
        ],
        "new_switches": [switch["id"] for switch in added["switches"]],
        "new_sensor_ids": [sensor["id"] for sensor in added["sensors"]],
        "shell_plan": commands,
        "load_comparison": (
            planner.compare_to_round_robin(old, add_switches, add_sensors, types)
            if add_sensors
            else None
        ),
        "head_cmdline": " ".join(Runner("net10").head_command()),
    }


def save_config(new):
    folder = paths.extended_config_dir()
    arbiter = json.loads(paths.config("arbiter").read_text())
    arbiter["zones"] = descriptor.to_arbiter_zones(new)
    for sensor in new["sensors"]:
        arbiter["sensor_names"].setdefault(sensor["ip"], sensor["description"])
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in (
        ("topology_descriptor", new),
        ("sensors", descriptor.to_sensors_json(new)),
        ("head_parameters", descriptor.to_head_parameters_json(new)),
        ("arbiter", arbiter),
    ):
        temporary = folder / f".{name}.tmp"
        temporary.write_text(json.dumps(content, indent=2))
        temporary.replace(folder / f"{name}.json")
    return f"{len(new['sensors'])} sensors, {len(new['zones'])} zones written"


def restart_head(runner):
    def running():
        return [pid for pid, name in runner.processes().items() if name == "head_service.py"]

    for pid in running():
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while running():
        if time.monotonic() > deadline:
            raise RuntimeError("the HEAD did not stop")
        time.sleep(0.2)
    runner.start_head(runner.namespaces())
    time.sleep(2)
    if not running():
        raise RuntimeError("the HEAD did not start again")
    return "HEAD restarted with the extended configuration"


def start_sensors(runner, plan):
    namespaces, started = runner.namespaces(), []
    for sensor in plan["new_descriptor"]["sensors"]:
        if sensor["id"] not in plan["new_sensor_ids"]:
            continue
        if sensor["host"] not in namespaces:
            raise RuntimeError(f"host {sensor['host']} is missing")
        runner.start_sensor(sensor["host"], namespaces[sensor["host"]])
        started.append(sensor["host"])
    return f"senders started on {', '.join(started) or 'no new hosts'}"


def apply_extension(plan):
    """Run a plan step by step. The report shows how far it got if a step fails."""
    from netpulse.launcher import Runner

    runner = Runner("net10")
    steps = (
        ("attach_to_live_network", lambda: attach.run(plan["shell_plan"])),
        ("regenerate_config", lambda: save_config(plan["new_descriptor"])),
        (
            "set_up_queues",
            lambda: f"queues on {qos.provision(attach.live_switches())} switch ports",
        ),
        ("restart_head", lambda: restart_head(runner)),
        ("launch_senders", lambda: start_sensors(runner, plan)),
    )
    phases = []
    for name, step in steps:
        try:
            phases.append({"phase": name, "ok": True, "detail": step()})
        except (Exception, SystemExit) as exc:
            phases.append({"phase": name, "ok": False, "error": str(exc)})
            break
    return {"phases": phases, "ok": all(phase["ok"] for phase in phases)}


def remove_extension():
    """Take everything that was added out of the network again."""
    folder = paths.extended_config_dir()
    extended = folder / "topology_descriptor.json"
    if extended.exists():
        original = json.loads(paths.config("topology_descriptor", "net10").read_text())
        attach.detach(original, json.loads(extended.read_text()))
    for leftover in folder.glob("*.json") if folder.exists() else ():
        leftover.unlink()
