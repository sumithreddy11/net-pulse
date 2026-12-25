"""The real controller with real OpenFlow messages, but switches that only remember them."""

import contextlib
import io
from types import SimpleNamespace

from ryu.lib import hub
from ryu.lib.packet import arp, ethernet, ipv4, packet, udp
from ryu.ofproto import ofproto_v1_3, ofproto_v1_3_parser

from netpulse.controller import controller
from tests.helpers import RuntimeTest

HEAD_MAC = "00:00:00:00:00:0b"


class FakeSwitch:
    ofproto = ofproto_v1_3
    ofproto_parser = ofproto_v1_3_parser

    def __init__(self, number):
        self.id = number
        self.sent = []

    def send_msg(self, message):
        self.sent.append(message)

    def rules(self, command=ofproto_v1_3.OFPFC_ADD):
        return [
            m
            for m in self.sent
            if isinstance(m, ofproto_v1_3_parser.OFPFlowMod) and m.command == command
        ]

    def deletions(self):
        return self.rules(ofproto_v1_3.OFPFC_DELETE)

    def packets_out(self):
        return [m for m in self.sent if isinstance(m, ofproto_v1_3_parser.OFPPacketOut)]


def output_ports(message):
    actions = getattr(message, "actions", None)
    if actions is None:
        actions = [a for instruction in message.instructions for a in instruction.actions]
    return [action.port for action in actions if hasattr(action, "port")]


class ControllerTest(RuntimeTest):
    """Switches 1 to 5, linked like the 10-sensor network."""

    LINKS = [(1, 1, 2, 1), (1, 2, 3, 1), (1, 3, 4, 1), (2, 2, 5, 1), (3, 2, 5, 2)]

    def setUp(self):
        super().setUp()
        output = contextlib.redirect_stdout(io.StringIO())
        self.output = output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        self.app = controller.TelemetryApp()
        self.addCleanup(self.app.close)
        # The tests call the handlers themselves.
        hub.kill(self.app.monitor_thread)
        self.switches = {number: FakeSwitch(number) for number in range(1, 6)}
        self.app.datapaths = dict(self.switches)
        for a, a_port, b, b_port in self.LINKS:
            self.app.topology_links |= {(a, a_port, b, b_port), (b, b_port, a, a_port)}
            self.app.switch_ports.setdefault(a, set()).add(a_port)
            self.app.switch_ports.setdefault(b, set()).add(b_port)
        self.app.switch_ports[3] |= {3, 4}
        self.app.switch_ports[5] |= set(range(3, 10))
        self.app._recompute_flood_ports()
        self.app._topology_changed_at = 0

    def link_event(self, a, a_port, b, b_port):
        end = lambda dpid, port: SimpleNamespace(dpid=dpid, port_no=port)  # noqa: E731
        return SimpleNamespace(link=SimpleNamespace(src=end(a, a_port), dst=end(b, b_port)))

    def port_status(self, number, port, reason="MODIFY", down=False):
        state = ofproto_v1_3.OFPPS_LINK_DOWN if down else 0
        message = SimpleNamespace(
            datapath=self.switches[number],
            desc=SimpleNamespace(port_no=port, state=state, config=0),
            reason=getattr(ofproto_v1_3, f"OFPPR_{reason}"),
        )
        self.app.port_status_handler(SimpleNamespace(msg=message))

    def packet_in(self, number, port, frame):
        frame.serialize()
        message = SimpleNamespace(
            datapath=self.switches[number],
            match={"in_port": port},
            data=bytes(frame.data),
            buffer_id=ofproto_v1_3.OFP_NO_BUFFER,
        )
        self.app.packet_in_handler(SimpleNamespace(msg=message))

    def reading(self, src="00:00:00:00:00:01", src_ip="10.0.0.1", dst=HEAD_MAC, dst_ip="10.0.0.11"):
        """A sensor's packet to the HEAD."""
        frame = packet.Packet()
        frame.add_protocol(ethernet.ethernet(dst=dst, src=src))
        frame.add_protocol(ipv4.ipv4(src=src_ip, dst=dst_ip, proto=17))
        frame.add_protocol(udp.udp(dst_port=5002))
        frame.add_protocol(b"{}")
        return frame

    def question(self, src="00:00:00:00:00:01", src_ip="10.0.0.1"):
        """An ARP broadcast."""
        frame = packet.Packet()
        frame.add_protocol(ethernet.ethernet(dst="ff:ff:ff:ff:ff:ff", src=src, ethertype=0x0806))
        frame.add_protocol(arp.arp(src_mac=src, src_ip=src_ip, dst_ip="10.0.0.11"))
        return frame

    def reply(self, number, body, xid=1, more=False):
        return SimpleNamespace(
            msg=SimpleNamespace(
                datapath=self.switches[number],
                xid=xid,
                flags=ofproto_v1_3.OFPMPF_REPLY_MORE if more else 0,
                body=body,
            )
        )
