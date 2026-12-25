"""Learns where hosts are and installs the forwarding rules, with a queue for each class."""

from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.lib.packet import arp, ether_types, ethernet, ipv4, packet, udp
from ryu.ofproto import ofproto_v1_3

from netpulse.controller.packet_in_guard import TELEMETRY_UDP_PORT, PacketInGuard

QUEUES = {"CRITICAL": 0, "HIGH": 1, "STANDARD": 2, "ROUTINE": 3}
SENSOR_COOKIE = 0xC250  # upper half of every sensor rule's cookie
# Limits a deletion to these rules, so that it leaves the backup path alone.
ONLY_SENSOR_RULES = {"cookie": SENSOR_COOKIE << 32, "cookie_mask": 0xFFFFFFFF << 32}


class Forwarding:
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        datapath = ev.msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        match = parser.OFPMatch()

        actions = [parser.OFPActionOutput(ofproto.OFPP_CONTROLLER, ofproto.OFPCML_NO_BUFFER)]

        instructions = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]

        mod = parser.OFPFlowMod(
            datapath=datapath, priority=0, match=match, instructions=instructions
        )

        self._send_flowmod(datapath, mod)

        print(f"[SWITCH] Table-miss installed on s{datapath.id}")
        self._packet_in_guard().install(datapath, self._send_flowmod)

    def _packet_in_guard(self):
        guard = getattr(self, "_packet_in_guard_state", None)
        if guard is None:
            guard = self._packet_in_guard_state = PacketInGuard()
        return guard

    def _get_queue_id(self, sensor_metadata):
        """Unknown traffic gets the ROUTINE queue; without one it would share queue 0 with
        critical sensors."""
        if not isinstance(sensor_metadata, dict):
            return QUEUES["ROUTINE"]

        slice_name = sensor_metadata.get("slice", "UNKNOWN")
        return QUEUES.get(slice_name, QUEUES["ROUTINE"])

    def _build_forwarding_actions(self, parser, out_port, sensor_metadata, dpid=None, in_port=None):
        """Select a configured slice queue before outputting the packet."""
        queue_id = self._get_queue_id(sensor_metadata)
        actions = []

        if queue_id is not None:
            actions.append(parser.OFPActionSetQueue(queue_id))

        if out_port == ofproto_v1_3.OFPP_FLOOD and dpid is not None:
            # Never fall back to raw OFPP_FLOOD on this cyclic topology.
            # Without port info or a settled topology, hold the flood
            # (empty action list = drop); hosts retransmit ARP.
            if not self.switch_ports.get(dpid) or not self._flood_allowed():
                self.flood_held_count += 1
                return actions
            for port_no in sorted(self.switch_ports[dpid]):
                if port_no == in_port:
                    continue
                if (dpid, port_no) in self.flood_blocked_ports:
                    continue
                if (dpid, port_no) in self.unavailable_ports:
                    continue
                actions.append(parser.OFPActionOutput(port_no))
        else:
            actions.append(parser.OFPActionOutput(out_port))
        return actions

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def packet_in_handler(self, ev):
        msg = ev.msg
        datapath = msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser

        try:
            in_port = msg.match["in_port"]

        except KeyError:
            return

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)

        if eth is None:
            return

        if eth.ethertype == (ether_types.ETH_TYPE_LLDP):
            return

        dst = eth.dst
        src = eth.src
        dpid = datapath.id

        src_ip = None
        dst_ip = None
        sensor_ip = None
        ip_header = pkt.get_protocol(ipv4.ipv4)
        arp_header = pkt.get_protocol(arp.arp)
        guard = self._packet_in_guard()
        repeat_key = (dpid, in_port, src, dst)
        repeat_actions = guard.recent_actions(repeat_key)
        if repeat_actions is not None:
            datapath.send_msg(
                parser.OFPPacketOut(
                    datapath=datapath,
                    buffer_id=msg.buffer_id,
                    in_port=in_port,
                    actions=repeat_actions,
                    data=msg.data if msg.buffer_id == ofproto.OFP_NO_BUFFER else None,
                )
            )
            return

        if ip_header is not None:
            src_ip = ip_header.src
            dst_ip = ip_header.dst

            # Learn the source MAC/IP association immediately.
            if src_ip in self.sensors:
                sensor_ip = self._learn_sensor_mapping(src, src_ip, "IPv4-SOURCE")
                self._edf_learn_switch_tier(dpid, src_ip)

            # If the destination is a configured sensor, remember
            # the destination IP as well. The destination MAC is the
            # Ethernet destination and is reliable when present.
            if dst_ip in self.sensors:
                if sensor_ip is None:
                    sensor_ip = dst_ip

                self._learn_sensor_mapping(dst, dst_ip, "IPv4-DESTINATION")

        elif arp_header is not None:
            # ARP is important because it reveals IP<->MAC identity
            # even before the first ICMP packet is exchanged.
            arp_src_ip = getattr(arp_header, "src_ip", None)
            arp_dst_ip = getattr(arp_header, "dst_ip", None)
            arp_src_mac = getattr(arp_header, "src_mac", src)
            arp_dst_mac = getattr(arp_header, "dst_mac", dst)

            if arp_src_ip in self.sensors:
                sensor_ip = self._learn_sensor_mapping(arp_src_mac, arp_src_ip, "ARP-SOURCE")

            if arp_dst_ip in self.sensors:
                if sensor_ip is None:
                    sensor_ip = arp_dst_ip

                # ARP requests may use an all-zero destination MAC.
                # Only save a real destination MAC.
                if arp_dst_mac and arp_dst_mac != "00:00:00:00:00:00":
                    self._learn_sensor_mapping(arp_dst_mac, arp_dst_ip, "ARP-DESTINATION")

        # If this packet did not expose a usable IP header, use the
        # persistent MAC registry as a fallback.
        if sensor_ip is None:
            sensor_ip = self._sensor_ip_from_mac(src)

        if sensor_ip is None:
            sensor_ip = self._sensor_ip_from_mac(dst)

        sensor_metadata = self._get_sensor_metadata(sensor_ip)
        sensor_priority = sensor_metadata.get("priority", 0)

        self.mac_to_port.setdefault(dpid, {})

        self.mac_to_port[dpid][src] = in_port

        is_inter_switch_port = any(
            (link_src == dpid and link_src_port == in_port)
            or (link_dst == dpid and link_dst_port == in_port)
            for link_src, link_src_port, link_dst, link_dst_port in self.topology_links
        )

        if not is_inter_switch_port:
            new_location = (dpid, in_port)
            old_location = self.mac_locations.get(src)

            if old_location != new_location:
                self.mac_locations[src] = new_location
                self.mac_learn_events += 1
                self._write_mac_status()

        if self.DEBUG_PACKET_LOGS:
            print(f"[MAC LEARN] s{dpid} {src} -> port {in_port}")

        if self.DEBUG_PACKET_LOGS and sensor_ip is not None:
            print()
            print("[SENSOR TRAFFIC]")
            print(f"  Sensor IP   : {sensor_ip}")
            print(f"  Sensor ID   : {sensor_metadata['sensor_id']}")
            print(f"  Type        : {sensor_metadata['sensor_type']}")
            print(f"  Class       : {sensor_metadata['sensor_class']}")
            print(f"  Priority    : P{sensor_priority}")
            print(f"  Slice       : {sensor_metadata['slice']}")
            print()

        self._log_event(
            "PACKET_IN",
            dpid,
            source_mac=src,
            destination_mac=dst,
            input_port=in_port,
            priority=sensor_priority,
            sensor_ip=sensor_ip,
            sensor_metadata=sensor_metadata,
        )

        destination_location = self.mac_locations.get(dst)

        if destination_location is None:
            out_port = ofproto.OFPP_FLOOD
        else:
            destination_switch, destination_port = destination_location
            if destination_switch == dpid:
                out_port = destination_port
            else:
                out_port = self._next_hop(dpid, destination_switch)
                if out_port is None:
                    out_port = ofproto.OFPP_FLOOD
                    print(f"[NO PATH] s{dpid} -> s{destination_switch}")
                    transport = pkt.get_protocol(udp.udp)
                    if arp_header is None and (
                        transport is None or transport.dst_port != TELEMETRY_UDP_PORT
                    ):
                        guard.drop_briefly(datapath, self._send_flowmod, in_port, src, dst)
                else:
                    print(f"[ROUTE] s{dpid} -> s{destination_switch} output={out_port}")

        actions = self._build_forwarding_actions(
            parser, out_port, sensor_metadata, dpid=dpid, in_port=in_port
        )

        if out_port != (ofproto.OFPP_FLOOD):
            match = parser.OFPMatch(in_port=in_port, eth_src=src, eth_dst=dst)

            instructions = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]

            flow_key = (sensor_ip, dpid, src, dst, in_port)

            # Preserve a dynamically escalated priority when the
            # packet-in handler sees this flow again.
            normal_priority = 100 + sensor_priority
            flow_priority = self.sensor_flow_priorities.get(flow_key, normal_priority)
            cookie = self._next_sensor_flow_cookie()
            mod = parser.OFPFlowMod(
                datapath=datapath,
                cookie=cookie,
                priority=flow_priority,
                idle_timeout=120,
                flags=datapath.ofproto.OFPFF_SEND_FLOW_REM,
                match=match,
                instructions=instructions,
            )

            self._send_flowmod(datapath, mod)
            guard.remember(repeat_key, actions)

            self.sensor_flow_priorities.setdefault(flow_key, flow_priority)
            lifecycle_metadata = {
                "switch_id": dpid,
                "sensor_ip": sensor_ip,
                "sensor_id": sensor_metadata.get("sensor_id"),
                "sensor_type": sensor_metadata.get("sensor_type"),
                "sensor_class": sensor_metadata.get("sensor_class"),
                "slice_name": sensor_metadata.get("slice"),
                "source_mac": src,
                "destination_mac": dst,
                "input_port": in_port,
                "output_port": out_port,
                "priority": flow_priority,
                "idle_timeout": 120,
                "hard_timeout": 0,
            }
            self._register_sensor_flow_cookie(flow_key, cookie, lifecycle_metadata)
            self._queue_flow_lifecycle("FLOW_INSTALLED", flow_key, cookie, lifecycle_metadata)

            if self.DEBUG_PACKET_LOGS:
                print(
                    f"[FLOW-MOD] "
                    f"s{dpid} "
                    f"{src} -> {dst} "
                    f"output={out_port} "
                    f"slice={sensor_metadata.get('slice', 'UNKNOWN')} "
                    f"class={sensor_metadata.get('sensor_class', 'UNKNOWN')} "
                    f"priority={flow_priority}"
                )

            self._log_event(
                "FLOW_INSTALLED",
                dpid,
                source_mac=src,
                destination_mac=dst,
                input_port=in_port,
                output_port=out_port,
                priority=sensor_priority,
                sensor_ip=sensor_ip,
                sensor_metadata=sensor_metadata,
            )

        data = None

        if msg.buffer_id == (ofproto.OFP_NO_BUFFER):
            data = msg.data

        out = parser.OFPPacketOut(
            datapath=datapath, buffer_id=msg.buffer_id, in_port=in_port, actions=actions, data=data
        )

        datapath.send_msg(out)

        if self.DEBUG_PACKET_LOGS:
            print(f"[PACKET-OUT] s{dpid} output={out_port}")

        self._log_event(
            "PACKET_OUT",
            dpid,
            source_mac=src,
            destination_mac=dst,
            input_port=in_port,
            output_port=out_port,
            priority=sensor_priority,
            sensor_ip=sensor_ip,
            sensor_metadata=sensor_metadata,
        )

    def _update_sensor_flow_priority(
        self,
        datapath,
        source_mac,
        destination_mac,
        input_port,
        sensor_ip,
        sensor_priority,
        observed_rate_kbps,
        anomaly,
    ):
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        normal_priority = 100 + sensor_priority
        anomaly_priority = 200 + sensor_priority

        flow_key = (sensor_ip, datapath.id, source_mac, destination_mac, input_port)
        current_priority = self.sensor_flow_priorities.get(flow_key, normal_priority)

        if anomaly:
            # Escalate immediately when a spike is detected.
            self.normal_flow_samples.pop(flow_key, None)
            target_priority = anomaly_priority

        else:
            target_priority = normal_priority

            if current_priority == anomaly_priority:

                if observed_rate_kbps < self.MIN_SPIKE_RATE_KBPS:
                    # Low-rate/idle recovery uses its own consecutive counter.
                    self.normal_flow_samples.pop(flow_key, None)

                    idle_count = self.idle_flow_samples.get(flow_key, 0) + 1
                    self.idle_flow_samples[flow_key] = idle_count

                    if idle_count < self.IDLE_SAMPLES_BEFORE_RESTORE:
                        return

                    self.idle_flow_samples.pop(flow_key, None)
                    self.normal_flow_samples.pop(flow_key, None)
                    print(
                        f"[IDLE RECOVERY CONFIRMED] s{datapath.id} "
                        f"sensor={sensor_ip}; restoring normal priority"
                    )

                else:
                    # Active traffic resets the idle counter.
                    self.idle_flow_samples.pop(flow_key, None)

                    normal_count = self.normal_flow_samples.get(flow_key, 0) + 1
                    self.normal_flow_samples[flow_key] = normal_count

                    if normal_count < self.NORMAL_SAMPLES_BEFORE_RESTORE:
                        return

                    self.normal_flow_samples.pop(flow_key, None)

        # Nothing to change
        if current_priority == target_priority:
            return

        match = parser.OFPMatch(in_port=input_port, eth_src=source_mac, eth_dst=destination_mac)

        # Resolve the destination using the same topology-aware
        # routing logic as packet_in_handler.
        destination_location = self.mac_locations.get(destination_mac)

        if destination_location is not None:
            destination_switch, destination_port = destination_location

            if destination_switch == datapath.id:
                out_port = destination_port
            else:
                out_port = self._next_hop(datapath.id, destination_switch)
        else:
            # Fallback for a destination learned locally.
            out_port = self.mac_to_port.get(datapath.id, {}).get(destination_mac)

        if out_port is None:
            print(
                f"[PRIORITY] Unable to update s{datapath.id}: "
                f"no output port for destination={destination_mac}"
            )
            return

        # mac_to_port can hold a stale sighting of the destination on the port this sensor's
        # packets now arrive on. Installing that would bounce the sensor's traffic back.
        if out_port == input_port:
            print(
                f"[PRIORITY] Refusing self-looping flow on s{datapath.id}: "
                f"in_port == out_port == {input_port} for destination={destination_mac}; "
                f"leaving the existing flow in place"
            )
            return

        delete_mod = parser.OFPFlowMod(
            **ONLY_SENSOR_RULES,
            datapath=datapath,
            command=ofproto.OFPFC_DELETE,
            out_port=ofproto.OFPP_ANY,
            out_group=ofproto.OFPG_ANY,
            match=match,
        )

        self._send_flowmod(datapath, delete_mod)

        sensor_metadata = self._get_sensor_metadata(sensor_ip)
        actions = self._build_forwarding_actions(parser, out_port, sensor_metadata)

        instructions = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]

        cookie = self._next_sensor_flow_cookie()
        add_mod = parser.OFPFlowMod(
            datapath=datapath,
            cookie=cookie,
            priority=target_priority,
            idle_timeout=120,
            flags=datapath.ofproto.OFPFF_SEND_FLOW_REM,
            match=match,
            instructions=instructions,
        )

        self._send_flowmod(datapath, add_mod)

        self.sensor_flow_priorities[flow_key] = target_priority
        lifecycle_metadata = {
            "switch_id": datapath.id,
            "sensor_ip": sensor_ip,
            "sensor_id": sensor_metadata.get("sensor_id"),
            "sensor_type": sensor_metadata.get("sensor_type"),
            "sensor_class": sensor_metadata.get("sensor_class"),
            "slice_name": sensor_metadata.get("slice"),
            "source_mac": source_mac,
            "destination_mac": destination_mac,
            "input_port": input_port,
            "output_port": out_port,
            "priority": target_priority,
            "idle_timeout": 120,
            "hard_timeout": 0,
        }
        self._register_sensor_flow_cookie(flow_key, cookie, lifecycle_metadata)
        self._queue_flow_lifecycle("FLOW_INSTALLED", flow_key, cookie, lifecycle_metadata)

        if anomaly:
            print(
                f"[PRIORITY ESCALATION] "
                f"s{datapath.id} "
                f"sensor={sensor_ip} "
                f"{current_priority} -> "
                f"{target_priority}"
            )

        else:
            print(
                f"[PRIORITY RESTORE] "
                f"s{datapath.id} "
                f"sensor={sensor_ip} "
                f"{current_priority} -> "
                f"{target_priority}"
            )

    def _next_sensor_flow_cookie(self):
        counter = getattr(self, "_sensor_flow_cookie_counter", 0) + 1
        if counter >= (1 << 32):
            raise RuntimeError("Sensor flow cookie space exhausted")
        self._sensor_flow_cookie_counter = counter
        return (SENSOR_COOKIE << 32) | counter

    def _register_sensor_flow_cookie(self, flow_key, cookie, metadata=None):
        active = getattr(self, "sensor_flow_cookies", None)
        reverse = getattr(self, "sensor_flow_cookie_keys", None)
        cookie_metadata = getattr(self, "sensor_flow_cookie_metadata", None)

        if active is None:
            active = self.sensor_flow_cookies = {}
        if reverse is None:
            reverse = self.sensor_flow_cookie_keys = {}
        if cookie_metadata is None:
            cookie_metadata = self.sensor_flow_cookie_metadata = {}

        # Retain old generations until their FlowRemoved notifications arrive.
        active[flow_key] = cookie
        reverse[cookie] = flow_key
        cookie_metadata[cookie] = dict(metadata or {})

    @set_ev_cls(ofp_event.EventOFPFlowRemoved, MAIN_DISPATCHER)
    def flow_removed_handler(self, ev):
        msg = ev.msg
        cookie = int(msg.cookie)
        reverse = getattr(self, "sensor_flow_cookie_keys", {})
        active = getattr(self, "sensor_flow_cookies", {})
        cookie_metadata = getattr(self, "sensor_flow_cookie_metadata", {})
        flow_key = reverse.get(cookie)
        switch_id = getattr(getattr(msg, "datapath", None), "id", "unknown")
        reason = msg.reason
        reason_names = {
            ofproto_v1_3.OFPRR_DELETE: "DELETE",
            ofproto_v1_3.OFPRR_IDLE_TIMEOUT: "IDLE_TIMEOUT",
            ofproto_v1_3.OFPRR_HARD_TIMEOUT: "HARD_TIMEOUT",
        }
        reason_name = reason_names.get(reason, f"UNKNOWN_{reason}")

        if flow_key is None:
            print(
                f"[FLOW-REMOVED] switch={switch_id} cookie={cookie:#x} "
                f"reason={reason_name} tracked=false action=IGNORED"
            )
            return

        metadata = cookie_metadata.get(cookie, {})
        self._queue_flow_lifecycle(
            "FLOW_REMOVED",
            flow_key,
            cookie,
            metadata,
            removal_reason=reason_name,
            duration_sec=getattr(msg, "duration_sec", None),
            duration_nsec=getattr(msg, "duration_nsec", None),
            packet_count=getattr(msg, "packet_count", None),
            byte_count=getattr(msg, "byte_count", None),
        )

        # Preserve existing unknown-reason behavior.
        if reason not in reason_names:
            print(
                f"[FLOW-REMOVED] switch={switch_id} sensor={flow_key[0]} "
                f"cookie={cookie:#x} reason={reason_name} action=RETAINED"
            )
            return

        reverse.pop(cookie, None)
        cookie_metadata.pop(cookie, None)

        if active.get(flow_key) != cookie:
            print(
                f"[FLOW-REMOVED] switch={switch_id} sensor={flow_key[0]} "
                f"cookie={cookie:#x} reason={reason_name} "
                "generation=STALE action=NEWER_STATE_PRESERVED"
            )
            return

        if reason == ofproto_v1_3.OFPRR_DELETE:
            active.pop(flow_key, None)
            print(
                f"[FLOW-REMOVED] switch={switch_id} sensor={flow_key[0]} "
                f"cookie={cookie:#x} reason=DELETE action=PRIORITY_PRESERVED"
            )
            return

        if reason in (ofproto_v1_3.OFPRR_IDLE_TIMEOUT, ofproto_v1_3.OFPRR_HARD_TIMEOUT):
            active.pop(flow_key, None)
            cleaned = []
            for name in (
                "sensor_flow_priorities",
                "normal_flow_samples",
                "idle_flow_samples",
                "previous_flow_sensor_stats",
            ):
                state = getattr(self, name, None)
                if state is not None and state.pop(flow_key, None) is not None:
                    cleaned.append(name)

            print(
                f"[FLOW-REMOVED] switch={switch_id} sensor={flow_key[0]} "
                f"cookie={cookie:#x} reason={reason_name} "
                f"action=STATE_CLEANED fields={','.join(cleaned) or 'none'}"
            )
