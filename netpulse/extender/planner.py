"""Chooses where new sensors go: each one joins the switch with the least traffic so far."""

import math

from netpulse.extender import catalog as sensor_catalog
from netpulse.extender import descriptor as topology
from netpulse.head import sensor_fault

# Class in the sensor catalog: class in the network, which sets priority and bandwidth queue.
NETWORK_CLASS = {"SAFETY_CRITICAL": "SAFETY", "HIGH": "CONDITION", "NORMAL": "PROCESS"}


def loads_kbps(description):
    loads = {switch["id"]: 0.0 for switch in description["switches"]}
    for sensor in description["sensors"]:
        loads[sensor["switch"]] += sensor["normal_rate_kbps"]
    return loads


def highest(values):
    return max(values, default=0)


def extend(description, add_switches=0, add_sensors=None, catalog=None, zone_size=5):
    """(new description, [(sensor id, type, switch)]). The input is not modified."""
    catalog = catalog if catalog is not None else sensor_catalog.load()
    wanted = {kind: count for kind, count in (add_sensors or {}).items() if count > 0}
    out = {
        **description,
        "switches": list(description["switches"]),
        "sensors": list(description["sensors"]),
        "switch_links": list(description.get("switch_links", [])),
        "zones": dict(description.get("zones", {})),
    }

    last = highest(int(switch["id"][2:]) for switch in out["switches"])
    previous = f"cs{last}"
    for number in range(last + 1, last + 1 + max(0, add_switches)):
        out["switches"].append({"id": f"cs{number}"})
        out["switch_links"].append([previous, f"cs{number}"])
        previous = f"cs{number}"

    # Host numbers double as the last part of the address; the HEAD uses one as well.
    used = [out["head"]["ip"], *(sensor["ip"] for sensor in out["sensors"])]
    address = highest(int(ip.rsplit(".", 1)[-1]) for ip in used)
    number = highest(int(sensor["id"].split("-")[-1]) for sensor in out["sensors"])
    if address + sum(wanted.values()) > 254:
        raise ValueError("the 10.0.0.0/24 network has no room for that many sensors")

    loads, placements, new_ips = loads_kbps(out), [], {}
    for kind, count in wanted.items():
        profile = sensor_catalog.get(catalog, kind)
        channel = dict(profile["channel"])
        plausibility = sensor_fault.translate_catalog_plausibility(
            profile.get("plausibility"), channel.get("type")
        )
        if plausibility:
            channel["plausibility"] = plausibility
        for _ in range(count):
            address, number = address + 1, number + 1
            switch = min(loads, key=loads.get)
            loads[switch] += profile["bandwidth_kbps"]
            sensor = {
                "id": f"SENSOR-{number:03d}",
                "ip": f"10.0.0.{address}",
                "host": f"ch{address}",
                "switch": switch,
                "sensor_type": kind,
                "sensor_class": NETWORK_CLASS[profile["sensor_class"]],
                "normal_rate_kbps": profile["bandwidth_kbps"],
                "description": f"{kind} sensor {number}",
                "channel": channel,
            }
            out["sensors"].append(sensor)
            placements.append((sensor["id"], kind, switch))
            new_ips.setdefault(kind, []).append(sensor["ip"])

    add_zones(out, new_ips, zone_size)
    topology.validate(out)
    return out, placements


def add_zones(out, new_ips, zone_size):
    """Group new sensors by type, unless someone already placed that type in a zone by hand."""
    zoned = {ip for zone in out["zones"].values() for ip in zone["sensors"]}
    known = {sensor["sensor_type"] for sensor in out["sensors"] if sensor["ip"] in zoned}
    for kind, ips in new_ips.items():
        if kind in known:
            continue
        for start in range(0, len(ips), zone_size):
            members = ips[start : start + zone_size]
            if len(members) < 2:
                continue
            number = 1
            while f"{kind}_zone_{number}" in out["zones"]:
                number += 1
            out["zones"][f"{kind}_zone_{number}"] = {
                "sensors": members,
                "critical_count": math.ceil(len(members) / 2),
            }


def compare_to_round_robin(description, add_switches, add_sensors, catalog=None):
    """How evenly traffic is spread, against simply taking the switches in turn."""
    catalog = catalog if catalog is not None else sensor_catalog.load()
    extended, _ = extend(description, add_switches, add_sensors, catalog)
    balanced = loads_kbps(extended)
    in_turn = {**dict.fromkeys(balanced, 0.0), **loads_kbps(description)}
    switches, position = list(in_turn), 0
    for kind, count in add_sensors.items():
        for _ in range(count):
            in_turn[switches[position % len(switches)]] += catalog[kind]["bandwidth_kbps"]
            position += 1

    def spread(loads):
        return max(loads.values()) - min(loads.values())

    return {
        "round_robin_loads": in_turn,
        "round_robin_spread": spread(in_turn),
        "optimized_loads": balanced,
        "optimized_spread": spread(balanced),
    }
