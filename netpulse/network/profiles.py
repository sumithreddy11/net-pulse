"""The three simulated networks: addresses, names and ports."""

from dataclasses import dataclass

from netpulse import paths

HEAD_PORT = 5002


@dataclass(frozen=True)
class Network:
    name: str
    sensors: int
    controller_port: int
    switch_prefix: str
    dpid_base: int
    host_prefix: str
    head_host: str
    head_ip: str
    head_mac: str
    switch_links: int = 6

    @property
    def switches(self):
        return [f"{self.switch_prefix}{i}" for i in range(1, 6)]

    @property
    def dpids(self):
        return {name: self.dpid_base + i for i, name in enumerate(self.switches)}

    @property
    def hosts(self):
        return [f"{self.host_prefix}{i}" for i in range(1, self.sensors + 1)]


NETWORKS = {
    network.name: network
    for network in (
        Network("net10", 10, 16636, "cs", 1, "ch", "ch11", "10.0.0.11", "00:00:00:00:00:0b", 5),
        Network(
            "net50", 50, 16639, "sc50s", 2001, "s50h", "s50head", "10.0.0.61", "00:00:00:00:50:61"
        ),
        Network(
            "net100",
            100,
            16638,
            "sc100s",
            1001,
            "s100h",
            "s100head",
            "10.0.0.31",
            "00:00:00:00:20:31",
        ),
    )
}


def current():
    return NETWORKS[paths.network()]
