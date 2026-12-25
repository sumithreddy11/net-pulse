"""The network as nodes and links, with their places in the 3D view."""

import json

from netpulse import paths
from netpulse.extender import descriptor
from netpulse.network import profiles

HOSTS_PER_ROW = 10
SCALED_ROLES = {
    "s1": "core",
    "s2": "distribution",
    "s3": "access",
    "s4": "distribution",
    "s5": "access",
}


def sensors():
    """All sensors of the running network, as they are described in topology_descriptor.json."""
    if paths.network() == "net10":
        return descriptor.load()["sensors"]
    network = profiles.current()
    channels = json.loads(paths.config("head_parameters").read_text())["sensors"]
    registry = json.loads(paths.config("sensors").read_text())["sensors"]
    result = []
    for number, (sensor_id, channel) in enumerate(channels.items(), 1):
        known = registry.get(channel["ip"], {})
        result.append(
            {
                "id": sensor_id,
                "ip": channel["ip"],
                "host": network.hosts[number - 1],
                "switch": "s3" if number <= network.sensors // 2 else "s5",
                "sensor_type": known.get("sensor_type"),
                "sensor_class": known.get("class"),
                "description": known.get("description"),
                "channel": channel,
            }
        )
    return result


def build():
    return build_net10(descriptor.load()) if paths.network() == "net10" else build_scaled()


def backup_route():
    """The links that sensors use while the backup path is active."""
    base, links = profiles.current().dpid_base - 1, []
    for sensor in json.loads(paths.config("backup_path").read_text())["sensors"]:
        names = [f"s{hop['switch'] - base}" for hop in sensor["hops"]]
        links += [list(link) for link in zip(names, names[1:]) if list(link) not in links]
    return links


def assemble(switches, hosts, links, positions, ports, rows):
    return {
        "nodes": switches + hosts,
        "switches": switches,
        "hosts": hosts,
        "links": [{"source": a, "target": b} for a, b in links],
        "layout": {
            "np": positions,
            "pm": ports,
            "rt": backup_route(),
            "cam": {
                "radius": 17 + rows * 1.3,
                "tx": 0,
                "ty": 0,
                "tz": 3.5,
            },
        },
    }


def build_net10(description):
    """Drawn from the topology file. Port numbers follow from the order in which links are made:
    first the original network, then whatever the Topology Extender added."""
    original = json.loads(paths.config("topology_descriptor", "net10").read_text())
    names = {switch["id"]: f"s{switch['id'][2:]}" for switch in description["switches"]}
    switches = [{"id": s, "label": s.upper(), "type": "switch"} for s in names.values()]
    ports, hosts, links, positions = {s: {} for s in names.values()}, [], [], {}
    places = dict.fromkeys(names, 0)
    left, step = -9, 18 / (len(names) - 1)

    def connect(a, b):
        links.append((a, b))
        ports[a][b] = len(ports[a]) + 1
        if b in ports:
            ports[b][a] = len(ports[b]) + 1

    def place(switch_id):
        index = list(names).index(switch_id)
        return left + step * index, 3 if index % 2 else 0

    def add_host(host, label, ip, switch_id):
        x, z = place(switch_id)
        column, row = places[switch_id] % 4, places[switch_id] // 4
        places[switch_id] += 1
        hosts.append({"id": host, "label": label, "type": "host", "ip": ip})
        connect(names[switch_id], host)
        positions[host] = [x - 1.5 + column, 0, z + 2 + 1.3 * row]

    for switch_id, name in names.items():
        x, z = place(switch_id)
        positions[name] = [x, 1.5, z]

    known_links = original["switch_links"]
    known_sensors = {sensor["id"] for sensor in original["sensors"]}
    added = [link for link in description["switch_links"] if link not in known_links]
    for a, b in known_links:
        connect(names[a], names[b])
    for sensor in description["sensors"]:
        if sensor["id"] in known_sensors:
            number = sensor["host"][2:]
            add_host(f"h{number}", f"H{number}", sensor["ip"], sensor["switch"])
    head = description["head"]
    add_host("hd", "HEAD", head["ip"], head["switch"])
    for a, b in added:
        connect(names[a], names[b])
    for sensor in description["sensors"]:
        if sensor["id"] not in known_sensors:
            number = sensor["host"][2:]
            add_host(f"h{number}", f"H{number}", sensor["ip"], sensor["switch"])
    return assemble(switches, hosts, links, positions, ports, -(-max(places.values()) // 4))


def build_scaled():
    """The 50- and 100-sensor networks: core, two distribution and two access switches."""
    network = profiles.current()
    half = network.sensors // 2
    switches = [
        {"id": s, "label": s.upper(), "type": "switch", "role": role}
        for s, role in SCALED_ROLES.items()
    ]
    links = [("s1", "s2"), ("s2", "s3"), ("s1", "s4"), ("s4", "s5"), ("s1", "hd")]
    links += [("s1", "s3"), ("s1", "s5")]
    ports = {
        "s1": {"s2": 1, "s4": 2, "hd": 3, "s3": 4, "s5": 5},
        "s2": {"s1": 1, "s3": 2},
        "s3": {"s2": 1, "s1": half + 2},
        "s4": {"s1": 1, "s5": 2},
        "s5": {"s4": 1, "s1": half + 2},
    }
    positions = {
        "s1": [0, 1.5, 0],
        "s2": [-6, 1.5, 2.5],
        "s4": [6, 1.5, 2.5],
        "s3": [-6, 1.5, 5],
        "s5": [6, 1.5, 5],
        "hd": [0, 0, -2.5],
    }
    hosts = []
    addresses = [sensor["ip"] for sensor in sensors()]
    for number, name in enumerate(network.hosts):
        host, place = f"h{number + 1}", number % half
        access, x = ("s3", -6) if number < half else ("s5", 6)
        hosts.append(
            {
                "id": host,
                "label": host.upper(),
                "type": "host",
                "name": name,
                "ip": addresses[number],
                "access": access,
            }
        )
        links.append((access, host))
        ports[access][host] = place + 2
        column, row = place % HOSTS_PER_ROW, place // HOSTS_PER_ROW
        positions[host] = [x - 4.5 + column, 0, 7.2 + row]
    hosts.append(
        {
            "id": "hd",
            "label": "HEAD",
            "type": "host",
            "name": network.head_host,
            "access": "s1",
            "ip": network.head_ip,
        }
    )
    rows = -(-half // HOSTS_PER_ROW)
    return assemble(switches, hosts, links, positions, ports, rows)
