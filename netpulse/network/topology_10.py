"""Mininet topology with 10 sensors on a five-switch ring with one branch.

sudo mn --custom netpulse/network/topology_10.py --topo net10 ...
"""

from mininet.link import TCLink
from mininet.topo import Topo

SENSORS_BY_SWITCH = {3: [1, 2], 4: [3, 4], 5: [5, 6, 7, 8, 9, 10]}


class Net10Topology(Topo):
    def build(self):
        switches = {
            i: self.addSwitch(f"cs{i}", dpid=f"{i:016x}", protocols="OpenFlow13")
            for i in range(1, 6)
        }
        self.addLink(switches[1], switches[2])
        self.addLink(switches[1], switches[3])
        self.addLink(switches[1], switches[4])
        # Both links into the HEAD's switch are limited to 100 Mbit/s.
        self.addLink(switches[2], switches[5], cls=TCLink, bw=100)
        self.addLink(switches[3], switches[5], cls=TCLink, bw=100)

        for switch, sensors in SENSORS_BY_SWITCH.items():
            for number in sensors:
                host = self.addHost(f"ch{number}", ip=f"10.0.0.{number}/24")
                self.addLink(host, switches[switch])

        head = self.addHost("ch11", ip="10.0.0.11/24", mac="00:00:00:00:00:0b")
        self.addLink(head, switches[5])


topos = {"net10": Net10Topology}
