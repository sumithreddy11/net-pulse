"""Mininet topology with 50 or 100 sensors.

One core switch, two distribution switches and one access switch behind each of them. The HEAD
is attached to the core. A second, direct core-access link gives every access switch two paths.
"""

from mininet.topo import Topo

from netpulse.network.profiles import NETWORKS

BRANCHES = 2


def host_address(network, number):
    """Sensors 11 and up start at .21; the 100-sensor network skips .31, its HEAD's address."""
    last = number if number <= 10 else number + 10
    if network.name == "net100" and last >= 31:
        last += 1
    return f"10.0.0.{last}/24"


class ScaledTopology(Topo):
    def build(self, name="net100"):
        network = NETWORKS[name]
        dpids = network.dpids
        switches = [
            self.addSwitch(switch, dpid=f"{dpids[switch]:016x}", protocols="OpenFlow13")
            for switch in network.switches
        ]
        core, access_switches = switches[0], []
        for branch in range(BRANCHES):
            distribution, access = switches[1 + 2 * branch : 3 + 2 * branch]
            self.addLink(core, distribution)
            self.addLink(distribution, access)
            access_switches.append(access)

        per_switch = network.sensors // BRANCHES
        for index, host_name in enumerate(network.hosts):
            number = index + 1
            host = self.addHost(
                host_name,
                ip=host_address(network, number),
                mac=f"00:00:00:00:00:{number:02x}",
            )
            self.addLink(host, access_switches[index // per_switch])

        head = self.addHost(network.head_host, ip=f"{network.head_ip}/24", mac=network.head_mac)
        self.addLink(head, core)

        for access in access_switches:
            self.addLink(core, access)
