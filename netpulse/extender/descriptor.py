"""The 10-sensor network in one file: topology_descriptor.json.

The converters produce the separate configuration files that the other programs read.
"""

import json

from netpulse import paths


def load(path=None):
    description = json.loads((path or paths.config("topology_descriptor")).read_text())
    validate(description)
    return description


def validate(description):
    switches = {switch["id"] for switch in description["switches"]}
    ids, ips = set(), {description["head"]["ip"]}
    for sensor in description["sensors"]:
        if sensor["id"] in ids:
            raise ValueError(f"duplicate sensor id {sensor['id']}")
        if sensor["ip"] in ips:
            raise ValueError(f"duplicate address {sensor['ip']}")
        if sensor["switch"] not in switches:
            raise ValueError(f"{sensor['id']} is on unknown switch {sensor['switch']}")
        ids.add(sensor["id"])
        ips.add(sensor["ip"])
    for name, zone in description.get("zones", {}).items():
        unknown = set(zone["sensors"]) - ips
        if unknown:
            raise ValueError(f"zone {name} contains unknown addresses: {sorted(unknown)}")


def to_sensors_json(description):
    classes = description["classes"]
    return {
        "sensors": {
            sensor["ip"]: {
                "host": sensor["host"].replace("ch", "h", 1),
                "sensor_id": sensor["id"],
                "sensor_type": sensor["sensor_type"],
                "class": sensor["sensor_class"],
                "priority": classes.get(sensor["sensor_class"], {}).get("priority"),
                "normal_rate_kbps": sensor["normal_rate_kbps"],
                "description": sensor["description"],
            }
            for sensor in description["sensors"]
        },
        "classes": classes,
    }


def to_head_parameters_json(description):
    sensors = {}
    for sensor in description["sensors"]:
        channel = dict(sensor["channel"])
        if channel.get("type") == "categorical":
            critical = channel.get("critical_values") or []
            channel.setdefault("allowed_states", (channel.get("normal_values") or []) + critical)
            channel.setdefault("critical_states", critical)
            channel.setdefault("warning_states", [])
        sensors[sensor["id"]] = {"ip": sensor["ip"], **channel}
    return {**description["meta"], "sensors": sensors}


def to_arbiter_zones(description):
    return description.get("zones", {})
