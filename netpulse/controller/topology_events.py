"""Reacts to switches, links and ports that appear or fail."""

import time

from ryu.controller import ofp_event
from ryu.controller.handler import DEAD_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.lib import hub
from ryu.topology import event as topology_event

from netpulse.controller.forwarding import ONLY_SENSOR_RULES


def compute_blocked_flood_ports(links, unavailable_ports):
    """Switch ports that must not take part in flooding.

    The networks contain loops, in which a broadcast would circulate forever. Flooding is
    therefore limited to a spanning tree, rooted at the lowest switch number. Normal routing
    still uses every link.
    """
    usable = set()
    for src, src_port, dst, dst_port in links:
        if (src, src_port) in unavailable_ports:
            continue
        if (dst, dst_port) in unavailable_ports:
            continue
        usable.add(tuple(sorted(((src, src_port), (dst, dst_port)))))

    adjacency = {}
    for end_a, end_b in usable:
        adjacency.setdefault(end_a[0], []).append((end_b[0], end_a, end_b))
        adjacency.setdefault(end_b[0], []).append((end_a[0], end_b, end_a))

    tree = set()
    visited = set()
    for root in sorted(adjacency):
        if root in visited:
            continue
        visited.add(root)
        queue = [root]
        while queue:
            node = queue.pop(0)
            for neighbour, local_end, remote_end in sorted(adjacency[node]):
                if neighbour in visited:
                    continue
                visited.add(neighbour)
                tree.add(tuple(sorted((local_end, remote_end))))
                queue.append(neighbour)

    blocked = set()
    for link in usable - tree:
        blocked.update(link)
    return blocked


class TopologyEvents:
    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def state_change_handler(self, ev):
        datapath = ev.datapath
        switch_id = datapath.id

        if ev.state == MAIN_DISPATCHER:
            # Register the current datapath after connection/reconnection.
            replaced = self.datapaths.get(switch_id)
            if replaced is not None and replaced is not datapath:
                self._clear_stats_session(replaced)
            self.datapaths[switch_id] = datapath
            self.mac_to_port.setdefault(switch_id, {})

            # Remove stale unavailable-port state for this switch.
            stale_ports = {key for key in self.unavailable_ports if key[0] == switch_id}
            self.unavailable_ports.difference_update(stale_ports)

            if stale_ports:
                print(
                    f"[RECONNECT CLEANUP] s{switch_id}: "
                    f"cleared {len(stale_ports)} stale port states"
                )

            print(f"[SWITCH] Connected: s{switch_id}")
            self._topology_changed_at = time.time()
            self.switch_ports[switch_id] = set()

            # Learn the switch's port list for loop-free flooding.
            datapath.send_msg(datapath.ofproto_parser.OFPPortDescStatsRequest(datapath, 0))

        elif ev.state == DEAD_DISPATCHER:
            # A connection that died before the OpenFlow handshake finished
            # has no datapath id and nothing registered: ignore it instead of
            # wiping topology/MAC state (OVS retries produce these in bursts).
            if switch_id is None:
                return
            # A late DEAD event from a replaced connection must not tear down
            # the state of the datapath that has since reconnected.
            if self.datapaths.get(switch_id) is not datapath:
                print(f"[SWITCH] Ignoring stale disconnect of s{switch_id}")
                return
            self.datapaths.pop(switch_id, None)

            self._clear_stats_session(datapath)
            self.mac_to_port.pop(switch_id, None)
            self.switch_ports.pop(switch_id, None)

            # Remove graph edges connected to the disconnected switch.
            old_edges = {
                edge for edge in self.topology_links if edge[0] == switch_id or edge[2] == switch_id
            }
            self.topology_links.difference_update(old_edges)

            # Forget MAC locations learned behind this switch.
            self.mac_locations = {
                mac: location
                for mac, location in self.mac_locations.items()
                if location[0] != switch_id
            }
            self._write_mac_status()

            # Remove unavailable-port state belonging to this switch.
            stale_ports = {key for key in self.unavailable_ports if key[0] == switch_id}
            self.unavailable_ports.difference_update(stale_ports)

            print(f"[SWITCH] Disconnected: s{switch_id}; removed {len(old_edges)} graph edges")

            self._invalidate_forwarding_flows("switch disconnected")

    @set_ev_cls(ofp_event.EventOFPPortDescStatsReply, MAIN_DISPATCHER)
    def port_desc_reply_handler(self, ev):
        datapath = ev.msg.datapath
        ofproto = datapath.ofproto
        # Accumulate: a multipart reply may arrive in several fragments.
        self.switch_ports.setdefault(datapath.id, set()).update(
            p.port_no for p in ev.msg.body if p.port_no <= ofproto.OFPP_MAX
        )
        self._topology_changed_at = time.time()
        print(f"[SWITCH] s{datapath.id} ports={sorted(self.switch_ports[datapath.id])}")

    @set_ev_cls(topology_event.EventLinkAdd)
    def topology_link_added(self, ev):
        link = ev.link
        edge = (link.src.dpid, link.src.port_no, link.dst.dpid, link.dst.port_no)
        reverse = (link.dst.dpid, link.dst.port_no, link.src.dpid, link.src.port_no)
        if edge in self.topology_links and reverse in self.topology_links:
            return
        # Physical links are bidirectional and topology_link_deleted removes BOTH directions;
        # add both too, otherwise a link re-learned from one side only (reverse LLDP lost
        # under Packet-In load) leaves a one-way graph and a permanent "NO PATH".
        self.topology_links.add(edge)
        self.topology_links.add(reverse)

        # A MAC learned on a port before LLDP revealed it as inter-switch
        # is wrong (it was only a flooded frame); forget it so it is
        # re-learned on the real host port.
        wrong = [
            mac
            for mac, loc in self.mac_locations.items()
            if loc in ((link.src.dpid, link.src.port_no), (link.dst.dpid, link.dst.port_no))
        ]
        for mac in wrong:
            self.mac_locations.pop(mac, None)
        if wrong:
            self._write_mac_status()

        print(
            f"[LINK ADDED] s{link.src.dpid}:"
            f"{link.src.port_no} <-> s{link.dst.dpid}:"
            f"{link.dst.port_no}"
        )
        self._recovery_on_restore("link added")

    @set_ev_cls(topology_event.EventLinkDelete)
    def topology_link_deleted(self, ev):
        link = ev.link
        edge = (link.src.dpid, link.src.port_no, link.dst.dpid, link.dst.port_no)
        reverse = (link.dst.dpid, link.dst.port_no, link.src.dpid, link.src.port_no)
        if edge not in self.topology_links and reverse not in self.topology_links:
            return

        self.topology_links.discard(edge)
        self.topology_links.discard(reverse)

        print(
            f"[LINK DELETED] s{link.src.dpid}:"
            f"{link.src.port_no} <-> s{link.dst.dpid}:"
            f"{link.dst.port_no}"
        )
        self._recovery_generation += 1
        affected = [(link.src.dpid, link.src.port_no), (link.dst.dpid, link.dst.port_no)]
        for endpoint_dpid in (link.src.dpid, link.dst.dpid):
            for src_dp, src_port, dst_dp, _dst_port in self.topology_links:
                if dst_dp == endpoint_dpid:
                    affected.append((src_dp, src_port))
        self._invalidate_forwarding_flows("link deleted", affected_ports=affected)

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def port_status_handler(self, ev):
        msg = ev.msg
        datapath = msg.datapath
        switch_id = datapath.id
        port = msg.desc
        port_no = port.port_no

        reason_names = {
            datapath.ofproto.OFPPR_ADD: "PORT_ADDED",
            datapath.ofproto.OFPPR_DELETE: "PORT_REMOVED",
            datapath.ofproto.OFPPR_MODIFY: "PORT_MODIFIED",
        }

        reason = reason_names.get(msg.reason, f"UNKNOWN_REASON_{msg.reason}")
        port_down = bool(port.state & datapath.ofproto.OFPPS_LINK_DOWN)
        # Hard link-failure detection for the congestion-aware backup path:
        # link state down OR administratively down on a monitored primary port.
        try:
            self._backup_link_event(
                switch_id,
                port_no,
                port_down or bool(port.config & datapath.ofproto.OFPPC_PORT_DOWN),
                reason,
            )
        except Exception as e:
            print("[BACKUP] link event error:", e)

        if port_no <= datapath.ofproto.OFPP_MAX:
            if msg.reason == datapath.ofproto.OFPPR_DELETE:
                self.switch_ports.get(switch_id, set()).discard(port_no)
            else:
                self.switch_ports.setdefault(switch_id, set()).add(port_no)

        port_key = (switch_id, port_no)
        was_unavailable = port_key in self.unavailable_ports

        if msg.reason == datapath.ofproto.OFPPR_DELETE:
            self.unavailable_ports.add(port_key)

        elif port_down:
            self.unavailable_ports.add(port_key)

        elif msg.reason in (
            datapath.ofproto.OFPPR_ADD,
            datapath.ofproto.OFPPR_MODIFY,
        ):
            self.unavailable_ports.discard(port_key)

        is_unavailable = port_key in self.unavailable_ports

        # Remove MAC locations learned on a port that is down or deleted.
        if msg.reason == datapath.ofproto.OFPPR_DELETE or port_down:
            removed_macs = [
                mac
                for mac, location in self.mac_locations.items()
                if location == (switch_id, port_no)
            ]
            if removed_macs:
                for mac in removed_macs:
                    self.mac_locations.pop(mac, None)
                self._write_mac_status()

        if was_unavailable != is_unavailable:
            print(f"[PORT STATE] s{switch_id} port={port_no} unavailable={is_unavailable}")
            if is_unavailable:
                self._recovery_generation += 1
                self._invalidate_forwarding_flows(
                    "port unavailable", affected_ports=[(switch_id, port_no)]
                )
            else:
                self._recovery_on_restore("port recovered")

        if msg.reason == datapath.ofproto.OFPPR_DELETE:
            event_type = "PORT_REMOVED"
        elif msg.reason == datapath.ofproto.OFPPR_ADD:
            event_type = "PORT_ADDED"
        elif port_down:
            event_type = "LINK_DOWN"
        else:
            event_type = "PORT_MODIFIED_OR_UP"

        print(
            f"[PORT STATUS] switch=s{switch_id} "
            f"port={port_no} reason={reason} "
            f"state={'DOWN' if port_down else 'UP'} "
            f"event={event_type}"
        )

        try:
            self._log_event(event_type=event_type, switch_id=switch_id, input_port=port_no)
            print(f"[EVENT SAVED] {event_type} s{switch_id} port={port_no}")
        except Exception as exc:
            print(f"[EVENT ERROR] s{switch_id} port={port_no}: {exc}")

    def _next_hop(self, source_switch, destination_switch):
        if source_switch == destination_switch:
            return None

        adjacency = {}
        for src, src_port, dst, dst_port in self.topology_links:
            if (src, src_port) in self.unavailable_ports:
                continue
            if (dst, dst_port) in self.unavailable_ports:
                continue
            adjacency.setdefault(src, []).append((dst, src_port))

        queue = [(source_switch, None)]
        visited = {source_switch}

        while queue:
            switch, first = queue.pop(0)
            for neighbor, out_port in adjacency.get(switch, []):
                if neighbor in visited:
                    continue
                next_first = out_port if first is None else first
                if neighbor == destination_switch:
                    return next_first
                visited.add(neighbor)
                queue.append((neighbor, next_first))

        return None

    def _flood_allowed(self):
        return time.time() - self._topology_changed_at >= self.FLOOD_SETTLE_SECONDS

    def _recompute_flood_ports(self):
        self._write_topology_status()
        blocked = compute_blocked_flood_ports(self.topology_links, self.unavailable_ports)
        if blocked != self.flood_blocked_ports:
            self.flood_blocked_ports = blocked
            print(f"[FLOOD TREE] flood-blocked inter-switch ports: {sorted(blocked)}")

    def _invalidate_forwarding_flows(self, reason, delete_flows=True, affected_ports=None):
        try:
            return self._invalidate_forwarding_flows_inner(reason, delete_flows, affected_ports)
        finally:
            if delete_flows:
                self._backup_reinstall_after_invalidate(reason)

    def _invalidate_forwarding_flows_inner(self, reason, delete_flows=True, affected_ports=None):
        """Delete the forwarding rules that a topology change made wrong. Table-miss rules and
        the priorities of sensors in trouble are kept."""
        # Keep the loop-free flood tree in step with every topology change.
        self._topology_changed_at = time.time()
        self._packet_in_guard().clear()
        self._recompute_flood_ports()

        if not delete_flows:
            print(f"[FLOOD TREE UPDATED] reason={reason}; flows kept")
            return

        deleted = 0

        if affected_ports:
            for dpid, port_no in affected_ports:
                dp = self.datapaths.get(dpid)
                if dp is None:
                    continue
                o, p = dp.ofproto, dp.ofproto_parser
                self._send_flowmod(
                    dp,
                    p.OFPFlowMod(
                        datapath=dp,
                        table_id=o.OFPTT_ALL,
                        command=o.OFPFC_DELETE,
                        out_port=port_no,
                        out_group=o.OFPG_ANY,
                        match=p.OFPMatch(),
                    ),
                )
            print(f"[FLOW INVALIDATION] out_port-based delete for {affected_ports}")

        else:
            # Ports learned on the old topology are no longer a valid fallback.
            self.mac_to_port = {dpid: {} for dpid in self.mac_to_port}

        for datapath in ([] if affected_ports else list(self.datapaths.values())):
            ofproto = datapath.ofproto
            parser = datapath.ofproto_parser
            seen_matches = set()

            for flow_key in list(self.sensor_flow_priorities):
                sensor_ip, flow_dpid, src, dst, in_port = flow_key

                if flow_dpid != datapath.id:
                    continue

                match_key = (in_port, src, dst)
                if match_key in seen_matches:
                    continue
                seen_matches.add(match_key)

                try:
                    match = parser.OFPMatch(in_port=in_port, eth_src=src, eth_dst=dst)
                    self._send_flowmod(
                        datapath,
                        parser.OFPFlowMod(
                            datapath=datapath,
                            command=ofproto.OFPFC_DELETE,
                            out_port=ofproto.OFPP_ANY,
                            out_group=ofproto.OFPG_ANY,
                            match=match,
                        ),
                    )
                    deleted += 1
                except Exception as exc:
                    print(f"[INVALIDATE ERROR] s{datapath.id}: {exc}")

        print(
            f"[FLOW INVALIDATION] reason={reason}; "
            f"targeted delete requests={deleted}; "
            f"priority state preserved"
        )

    def _recovery_on_restore(self, reason):
        if not self._recovery_cfg.get("enabled"):
            self._invalidate_forwarding_flows(reason)
            return
        self._invalidate_forwarding_flows(
            reason + " (flood tree only; flows held)", delete_flows=False
        )
        hold = float(self._recovery_cfg.get("hold_down_s", 5))
        self._recovery_deadline = time.time() + hold
        self._recovery_pending_gen = self._recovery_generation
        if not self._recovery_worker_active:
            self._recovery_worker_active = True
            self._emit_event(
                "RECOVERY_HOLD",
                reason,
                f"Link/port restored ({reason}); keeping flows on the working path",
                {"hold_down_s": hold},
                f"Wait until stable for {hold:.0f}s, then migrate flows gradually",
                "No flow flush at the instant of recovery",
            )
            hub.spawn(self._recovery_worker, reason, time.time())

    def _recovery_worker(self, reason, started):
        try:
            while time.time() < self._recovery_deadline:
                hub.sleep(0.25)
            if self._recovery_pending_gen != self._recovery_generation:
                self._emit_event(
                    "RECOVERY_CANCEL",
                    reason,
                    "A failure occurred during the hold-down",
                    {},
                    "Migration cancelled; failure handling already re-routed",
                    "A new hold-down starts at the next restoration",
                )
                return
            moved = self._recovery_staggered_invalidate(reason)
            self._emit_event(
                "RECOVERY_MIGRATE",
                reason,
                f"Link stable for {time.time() - started:.1f}s",
                {
                    "flows_invalidated": moved,
                    "stagger_ms": self._recovery_cfg.get("stagger_ms", 100),
                },
                "Flows re-learn paths one by one, least critical first",
                "No burst of packet-ins; critical flows move last",
            )
        finally:
            self._recovery_worker_active = False

    def _recovery_staggered_invalidate(self, reason):
        stagger = float(self._recovery_cfg.get("stagger_ms", 100)) / 1000.0
        items = []
        for datapath in list(self.datapaths.values()):
            seen = set()
            for flow_key, prio in list(self.sensor_flow_priorities.items()):
                sensor_ip, flow_dpid, src, dst, in_port = flow_key
                if flow_dpid != datapath.id:
                    continue
                match_key = (in_port, src, dst)
                if match_key in seen:
                    continue
                seen.add(match_key)
                items.append((prio, datapath.id, datapath, in_port, src, dst))
        # least critical first; escalated (anomalous) flows last
        items.sort(key=lambda it: (it[0], it[1]))
        moved = 0
        for prio, _dpid, datapath, in_port, src, dst in items:
            ofproto = datapath.ofproto
            parser = datapath.ofproto_parser
            try:
                match = parser.OFPMatch(in_port=in_port, eth_src=src, eth_dst=dst)
                self._send_flowmod(
                    datapath,
                    parser.OFPFlowMod(
                        **ONLY_SENSOR_RULES,
                        datapath=datapath,
                        command=ofproto.OFPFC_DELETE,
                        out_port=ofproto.OFPP_ANY,
                        out_group=ofproto.OFPG_ANY,
                        match=match,
                    ),
                )
                moved += 1
            except Exception as exc:
                print(f"[RECOVERY INVALIDATE ERROR] s{datapath.id}: {exc}")
            if stagger > 0:
                hub.sleep(stagger)
        print(f"[RECOVERY] reason={reason}; staggered flow invalidation={moved}")
        return moved
