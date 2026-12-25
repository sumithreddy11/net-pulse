"""Stops a burst of unmatched packets from starving the controller.

After a link failure the affected rules are deleted, so every packet of a bulk flow misses the
table. Handling them all delayed LLDP past Ryu's link timeout; healthy links were then deleted,
which caused still more misses. Two limits break that loop:
- switches meter their table-miss traffic. LLDP, ARP and sensor telemetry have their own unmetered
  rules: limiting them too made a 50-sensor network lose readings while it started;
- repeats of a flow whose rule was just installed are forwarded without being processed again.
SDN_TABLE_MISS_PPS sets the per-switch limit (default 100); 0 disables it.
"""

import os
import time

BULK_METER = 1
TELEMETRY_UDP_PORT = 5002
DROP_PRIORITY, SENSOR_MISS_PRIORITY = 1, 2


class PacketInGuard:
    def __init__(self, pps=None, window_s=1.0, clock=time.monotonic):
        self.pps = int(os.environ.get("SDN_TABLE_MISS_PPS", "100")) if pps is None else pps
        self.window_s, self.clock = window_s, clock
        self._recent = {}

    def install(self, datapath, send_flowmod):
        """Call after the plain table-miss rule is installed: a switch without meter support
        rejects these messages and keeps that rule."""
        if self.pps <= 0:
            return
        o, p = datapath.ofproto, datapath.ofproto_parser
        datapath.send_msg(p.OFPMeterMod(datapath, o.OFPMC_DELETE, o.OFPMF_PKTPS, BULK_METER, []))
        datapath.send_msg(
            p.OFPMeterMod(
                datapath,
                o.OFPMC_ADD,
                o.OFPMF_PKTPS | o.OFPMF_BURST,
                BULK_METER,
                [p.OFPMeterBandDrop(rate=self.pps, burst_size=self.pps)],
            )
        )
        to_controller = p.OFPInstructionActions(
            o.OFPIT_APPLY_ACTIONS, [p.OFPActionOutput(o.OFPP_CONTROLLER, o.OFPCML_NO_BUFFER)]
        )
        for priority, match, instructions in (
            (SENSOR_MISS_PRIORITY, p.OFPMatch(eth_type=0x0806), [to_controller]),
            (
                SENSOR_MISS_PRIORITY,
                p.OFPMatch(eth_type=0x0800, ip_proto=17, udp_dst=TELEMETRY_UDP_PORT),
                [to_controller],
            ),
            (0, p.OFPMatch(), [p.OFPInstructionMeter(BULK_METER), to_controller]),
        ):
            send_flowmod(
                datapath,
                p.OFPFlowMod(
                    datapath=datapath, priority=priority, match=match, instructions=instructions
                ),
            )

    def drop_briefly(self, datapath, send_flowmod, in_port, src, dst):
        """No route to a known host: let the switch drop this flow for a second."""
        p = datapath.ofproto_parser
        send_flowmod(
            datapath,
            p.OFPFlowMod(
                datapath=datapath,
                priority=DROP_PRIORITY,
                hard_timeout=1,
                match=p.OFPMatch(in_port=in_port, eth_src=src, eth_dst=dst),
                instructions=[],
            ),
        )

    def remember(self, key, actions):
        if len(self._recent) > 4096:
            self._recent.clear()
        self._recent[key] = (self.clock(), actions)

    def recent_actions(self, key):
        hit = self._recent.get(key)
        return hit[1] if hit and self.clock() - hit[0] < self.window_s else None

    def clear(self):
        self._recent.clear()
