"""Checks a network's configuration files against its generated topology, without starting it."""

import argparse
import json

from netpulse import paths
from netpulse.network.profiles import NETWORKS
from netpulse.network.topology_scaled import ScaledTopology


def load(name, network):
    return json.loads(paths.config(name, network).read_text())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_profile(name):
    network = NETWORKS[name]
    topology = ScaledTopology(name)
    registry = load("sensors", name)["sensors"]
    parameters = load("head_parameters", name)["sensors"]
    adaptive, arbiter, backup = (load(f, name) for f in ("adaptive", "arbiter", "backup_path"))

    address = {host: topology.nodeInfo(host)["ip"].split("/")[0] for host in network.hosts}
    require(set(address.values()) == set(registry), "Topology and sensor registry disagree")
    require(network.head_ip not in registry, "The HEAD's address is also a sensor address")
    for host, ip in address.items():
        sensor = registry[ip]
        require(sensor["host"] == host, f"Sensor registry names the wrong host for {ip}")
        require(
            parameters.get(sensor["sensor_id"], {}).get("ip") == ip,
            f"Measurement profile of {sensor['sensor_id']} has the wrong address",
        )
    require(
        {sensor["sensor_id"] for sensor in registry.values()} == set(parameters),
        "Sensor registry and measurement profiles list different sensors",
    )

    dpids = network.dpids
    switch_ports, ingress = set(), {}
    for src, dst, link in topology.links(withInfo=True):
        for node, peer, port in ((src, dst, link["port1"]), (dst, src, link["port2"])):
            if node not in dpids:
                continue
            if peer in dpids:
                switch_ports.add((dpids[node], port))
            elif peer in address:
                ingress[address[peer]] = {
                    "switch": dpids[node],
                    "port": port,
                    "source_mac": topology.nodeInfo(peer)["mac"],
                }

    monitored = {(adaptive["switch"], port) for port in adaptive["ports"]}
    require(monitored and monitored <= switch_ports, "Adaptive polling watches an unknown link")
    primary = {(backup["primary"]["switch"], port) for port in backup["primary"]["ports"]}
    require(primary <= switch_ports, "The backup path protects an unknown link")
    require(
        {(link["switch"], link["port"]) for link in arbiter["links"]} <= switch_ports,
        "The arbiter configuration names an unknown link",
    )
    require(
        arbiter["canonical_network"]
        == {"enabled": True, "destination_mac": network.head_mac, "sensors": ingress},
        "Sensor ingress ports disagree with the topology",
    )
    require(set(arbiter["sensor_names"]) == set(registry), "Arbiter sensor names are incomplete")
    return {"network": name, "sensors": len(registry), "switches": dpids, "ingress": ingress}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("network", choices=["net50", "net100"])
    result = validate_profile(parser.parse_args().network)
    print(f"{result['network']}: {result['sensors']} sensors, configuration is consistent")
