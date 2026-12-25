"""Turns the counters reported by the switches into traffic rates."""

import math
import time

from ryu.controller import ofp_event
from ryu.controller.handler import MAIN_DISPATCHER, set_ev_cls

from netpulse.controller.database import _sqlite_safe_counter


class TrafficStats:
    RATE_MAX_AGE_S = 10.0

    @set_ev_cls(ofp_event.EventOFPFlowStatsReply, MAIN_DISPATCHER)
    def flow_stats_reply_handler(self, ev):
        datapath = ev.msg.datapath

        completed_stats = self._complete_stats_reply(
            ev.msg, "FLOW", self._pending_flow_stats_replies, self._expired_flow_stats_replies
        )
        if completed_stats is None:
            return
        reply_timestamp = time.time()
        reply_monotonic = time.monotonic()
        conn = None

        try:
            conn = self._db_connect(self.HANDLER_DB_TIMEOUT)
            cursor = conn.cursor()
            canon_agg = {}
            canon_map, canon_dst = self._canonical_ingress_map()
            for stat in completed_stats:
                is_canon = False
                priority = stat.priority
                packet_count = stat.packet_count
                byte_count = stat.byte_count
                duration = getattr(stat, "duration_sec", 0)
                match = stat.match

                source_mac = match.get("eth_src", "")
                destination_mac = match.get("eth_dst", "")
                input_port = match.get("in_port", 0)

                output_port = 0

                try:
                    instructions = stat.instructions

                    for instruction in instructions:
                        if hasattr(instruction, "actions"):
                            for action in instruction.actions:
                                if hasattr(action, "port"):
                                    output_port = action.port

                except Exception:
                    output_port = 0

                # Only traffic sent by a sensor counts, not traffic sent to it.
                sensor_ip = self._sensor_ip_from_mac(source_mac)
                sensor_source = sensor_ip is not None
                destination_sensor_ip = self._sensor_ip_from_mac(destination_mac)

                # Some switches may expose IPv4 match fields directly.
                if sensor_ip is None:
                    ipv4_source = match.get("ipv4_src", None)

                    if ipv4_source in self.sensors and (
                        not self.strict_identity or self._identity_allowed(source_mac, ipv4_source)
                    ):
                        sensor_ip = ipv4_source
                        sensor_source = True

                if destination_sensor_ip is None:
                    ipv4_destination = match.get("ipv4_dst", None)

                    if ipv4_destination in self.sensors:
                        destination_sensor_ip = ipv4_destination

                sensor_metadata = self._get_sensor_metadata(sensor_ip)

                observed_rate_kbps = 0.0
                anomaly = False
                rate_sample_valid = False

                if sensor_ip is not None and sensor_source:
                    flow_sensor_key = (
                        sensor_ip,
                        datapath.id,
                        source_mac,
                        destination_mac,
                        input_port,
                        getattr(stat, "table_id", 0),
                        getattr(stat, "cookie", 0),
                        priority,
                    )
                    is_canon = (
                        canon_map.get(sensor_ip) == (datapath.id, input_port)
                        and str(destination_mac).lower() == canon_dst
                    )

                    previous = self.previous_flow_sensor_stats.get(flow_sensor_key)
                    current_timestamp = reply_monotonic
                    flow_identity = (getattr(stat, "table_id", 0), getattr(stat, "cookie", 0))
                    duration_ns = duration * 1_000_000_000 + getattr(stat, "duration_nsec", 0)
                    if previous is not None and (
                        previous["identity"] != flow_identity
                        or duration_ns < previous["duration_ns"]
                    ):
                        previous = None

                    if previous is not None:
                        time_delta = current_timestamp - previous["timestamp"]

                        byte_delta = byte_count - previous["bytes"]

                        max_rate_kbps = self._highest_believable_mbps() * 1000.0

                        if byte_delta >= 0 and time_delta >= 0.25:
                            candidate_rate_kbps = byte_delta * 8.0 / time_delta / 1000.0

                            if candidate_rate_kbps <= max_rate_kbps:
                                observed_rate_kbps = candidate_rate_kbps
                                rate_sample_valid = True
                            else:
                                print(
                                    f"[RATE SAMPLE REJECTED] "
                                    f"s{datapath.id} sensor={sensor_ip} "
                                    f"rate={candidate_rate_kbps:.2f} kbps "
                                    f"exceeds {max_rate_kbps:.2f} kbps"
                                )

                        elif byte_delta < 0:
                            print(
                                f"[RATE SAMPLE RESET] s{datapath.id} "
                                f"sensor={sensor_ip}: byte counter decreased"
                            )

                    # Save the current counters even after a reset so the
                    # next sample has a fresh baseline.
                    self.previous_flow_sensor_stats[flow_sensor_key] = {
                        "timestamp": current_timestamp,
                        "bytes": byte_count,
                        "identity": flow_identity,
                        "duration_ns": duration_ns,
                    }

                    # The first sample and counter-reset samples are not
                    # valid rate measurements; they must not restore priority.
                    if is_canon:
                        self._canon_accumulate(
                            canon_agg,
                            sensor_ip,
                            stat,
                            previous,
                            byte_count,
                            packet_count,
                            duration_ns,
                            reply_monotonic,
                            datapath,
                            source_mac,
                            destination_mac,
                            input_port,
                            sensor_metadata,
                            output_port,
                        )
                    if rate_sample_valid and not is_canon:
                        anomaly = self._detect_sensor_spike(sensor_ip, observed_rate_kbps)

                        # A request from the HEAD raises the priority, but the stored `anomaly`
                        # always shows what was really measured.
                        pre_escalated = sensor_ip in self._arbiter_escalated

                        self._update_sensor_flow_priority(
                            datapath,
                            source_mac,
                            destination_mac,
                            input_port,
                            sensor_ip,
                            sensor_metadata.get("priority", 0),
                            observed_rate_kbps,
                            anomaly or pre_escalated,
                        )

                cursor.execute(
                    """
                    INSERT INTO flows (
                        timestamp,
                        switch_id,
                        priority,
                        input_port,
                        source_mac,
                        destination_mac,
                        output_port,
                        packets,
                        bytes,
                        duration,
                        sensor_ip,
                        sensor_id,
                        sensor_type,
                        sensor_class,
                        slice_name,
                        normal_rate_kbps,
                        observed_rate_kbps,
                        rate_sample_valid,
                        anomaly
                    )
                    VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        reply_timestamp,
                        datapath.id,
                        priority,
                        input_port,
                        source_mac,
                        destination_mac,
                        output_port,
                        packet_count,
                        byte_count,
                        duration,
                        sensor_ip,
                        sensor_metadata.get("sensor_id"),
                        sensor_metadata.get("sensor_type"),
                        sensor_metadata.get("sensor_class"),
                        sensor_metadata.get("slice"),
                        sensor_metadata.get("normal_rate_kbps", 0.0),
                        observed_rate_kbps,
                        int(rate_sample_valid and not is_canon),
                        int(anomaly),
                    ),
                )

            self._canon_emit(cursor, canon_agg, reply_timestamp, reply_monotonic)
            conn.commit()

        except Exception as e:
            print("[DATABASE] Flow logging error:", e)

        finally:
            if conn is not None:
                conn.close()

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def port_stats_reply_handler(self, ev):
        datapath = ev.msg.datapath
        switch_id = datapath.id

        # Process only complete logical replies.
        completed_stats = self._complete_stats_reply(
            ev.msg, "PORT", self._pending_port_stats_replies, self._expired_port_stats_replies
        )
        if completed_stats is None:
            return

        now = time.time()
        conn = None

        try:
            conn = self._db_connect(self.HANDLER_DB_TIMEOUT)
            cursor = conn.cursor()

        except Exception as e:
            print("[DATABASE] Could not open database:", e)

            return

        for stat in completed_stats:
            port_no = stat.port_no
            rx_packets = stat.rx_packets
            tx_packets = stat.tx_packets
            rx_bytes = stat.rx_bytes
            tx_bytes = stat.tx_bytes

            rx_drops = getattr(stat, "rx_dropped", 0)
            tx_drops = getattr(stat, "tx_dropped", 0)

            try:
                cursor.execute(
                    """
                    INSERT INTO ports (
                        timestamp,
                        switch_id,
                        port,
                        rx_packets,
                        tx_packets,
                        rx_bytes,
                        tx_bytes,
                        rx_drops,
                        tx_drops
                    )
                    VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        now,
                        switch_id,
                        port_no,
                        _sqlite_safe_counter(rx_packets),
                        _sqlite_safe_counter(tx_packets),
                        _sqlite_safe_counter(rx_bytes),
                        _sqlite_safe_counter(tx_bytes),
                        _sqlite_safe_counter(rx_drops),
                        _sqlite_safe_counter(tx_drops),
                    ),
                )

            except Exception as e:
                print("[DATABASE] Port insert error:", e)

            if port_no == datapath.ofproto.OFPP_LOCAL:
                continue

            key = (switch_id, port_no)
            previous = self.previous_port_stats.get(key)
            current_rate = 0.0

            if previous is not None:
                previous_timestamp = previous["timestamp"]

                previous_rx_bytes = previous["rx_bytes"]

                previous_tx_bytes = previous["tx_bytes"]

                time_delta = now - previous_timestamp
                # Prefer the switch's own clock: under load, replies reach the controller late.
                dur_now = getattr(stat, "duration_sec", None)
                if dur_now is not None and previous.get("duration") is not None:
                    dur_now = dur_now + getattr(stat, "duration_nsec", 0) / 1e9
                    if dur_now > previous["duration"]:
                        time_delta = dur_now - previous["duration"]

                if 0 < time_delta < 0.5:
                    continue

                # A delayed counter update can look like more than the link can carry. Keep
                # the older counters, so the next sample averages over the real time.
                if time_delta > 0:
                    peak = (
                        max(rx_bytes - previous_rx_bytes, tx_bytes - previous_tx_bytes)
                        * 8.0
                        / time_delta
                        / 1e6
                    )
                    if peak > self._highest_believable_mbps():
                        print(
                            f"[RATE] s{switch_id} port {port_no}: implausible {peak:.1f} Mbps "
                            f"over {time_delta:.2f}s rejected"
                        )
                        continue

                if time_delta > 0:
                    rx_byte_delta = rx_bytes - previous_rx_bytes
                    tx_byte_delta = tx_bytes - previous_tx_bytes

                    # Reject the complete rate sample if either counter decreased.
                    if rx_byte_delta < 0 or tx_byte_delta < 0:
                        print(f"[PORT COUNTER RESET] S{switch_id} Port {port_no}")

                        if rx_byte_delta < 0:
                            print(
                                f"RX decreased by {-rx_byte_delta} bytes "
                                f"(previous={previous_rx_bytes}, current={rx_bytes})"
                            )

                        if tx_byte_delta < 0:
                            print(
                                f"TX decreased by {-tx_byte_delta} bytes "
                                f"(previous={previous_tx_bytes}, current={tx_bytes})"
                            )

                        print("[PORT RATE REJECTED] Sample excluded; new baseline established.")

                    else:
                        rx_mbps = rx_byte_delta * 8.0 / time_delta / 1_000_000.0
                        tx_mbps = tx_byte_delta * 8.0 / time_delta / 1_000_000.0
                        current_rate = max(rx_mbps, tx_mbps)

                        if switch_id == self.ADAPTIVE_SWITCH and port_no in self.ADAPTIVE_PORTS:
                            self._port_rates[(switch_id, port_no)] = current_rate
                            self._port_rate_ts[(switch_id, port_no)] = now

            self.previous_port_stats[key] = {
                "timestamp": now,
                "duration": (
                    (stat.duration_sec + stat.duration_nsec / 1e9)
                    if getattr(stat, "duration_sec", None) is not None
                    else None
                ),
                "rx_bytes": rx_bytes,
                "tx_bytes": tx_bytes,
            }

        try:
            conn.commit()

        except Exception as e:
            print("[DATABASE] Commit error:", e)

        finally:
            if conn is not None:
                conn.close()

        if switch_id == self.ADAPTIVE_SWITCH:
            required_ports = set(self.ADAPTIVE_PORTS)

            self._backup_path_tick()

            fresh_ports = {
                p
                for p in required_ports
                if now - self._port_rate_ts.get((switch_id, p), -1e18) <= self.RATE_MAX_AGE_S
            }

            if required_ports and fresh_ports == required_ports:
                maximum_rate = max(self._port_rates[(switch_id, p)] for p in required_ports)

                self._update_adaptive_polling(maximum_rate)

            else:
                print(
                    "[ADAPTIVE] Waiting for all configured monitored "
                    f"ports ({len(fresh_ports)}/{len(required_ports)} fresh within "
                    f"{self.RATE_MAX_AGE_S:.0f}s). "
                    "Retaining previous adaptive decision."
                )

    def _detect_sensor_spike(self, sensor_ip, observed_rate_kbps):
        sensor = self._get_sensor_by_ip(sensor_ip)

        if sensor is None:
            return False

        try:
            normal_rate = float(sensor.get("normal_rate_kbps", 0))
            observed_rate = float(observed_rate_kbps)

        except (TypeError, ValueError):
            return False

        if not math.isfinite(normal_rate) or normal_rate <= 0:
            return False

        if not math.isfinite(observed_rate):
            return False

        if observed_rate < self.MIN_SPIKE_RATE_KBPS:
            return False

        threshold = normal_rate * self.SPIKE_MULTIPLIER

        return observed_rate >= threshold

    def _highest_believable_mbps(self):
        return 1.5 * float(self.link_capacity_mbps)
