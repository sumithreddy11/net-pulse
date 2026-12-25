"""Measures how much each sensor sends, at the port where it enters the network.

A sensor's packets can match several rules, for example while the backup path is active. Adding
them up at the entry port gives one rate per sensor and counts every packet once.
"""

import json

from netpulse import paths
from netpulse.controller import backup_path


class SensorRates:
    SENSOR_RATE_WINDOW_S = 5.0

    def _canonical_ingress_map(self):
        """({sensor IP: (switch, port) where it is connected}, MAC address of the HEAD)"""
        if getattr(self, "_canon_cache", None) is not None:
            return self._canon_cache
        m, dst = {}, ""
        try:
            canonical = json.loads(paths.config("arbiter").read_text()).get("canonical_network", {})
            dst = str(canonical.get("destination_mac", "")).lower()
            for ip, spec in canonical.get("sensors", {}).items():
                if "switch" in spec and "port" in spec:
                    m[ip] = (int(spec["switch"]), int(spec["port"]))
        except Exception as e:
            print("[CANON] config error:", e)
        self._canon_cache = (m, dst)
        self._canon_prev_t = {}
        print(f"[CANON] aggregation at access ingress for {len(m)} sensors")
        return self._canon_cache

    def _canon_accumulate(
        self,
        agg,
        ip,
        stat,
        previous,
        byte_count,
        packet_count,
        duration_ns,
        now_mono,
        dp,
        src,
        dst,
        in_port,
        meta,
        out_port,
    ):
        a = agg.setdefault(
            ip,
            {
                "delta": 0,
                "valid": True,
                "rules": 0,
                "bytes": 0,
                "packets": 0,
                "backup_bytes": 0,
                "primary": False,
                "meta": meta,
                "src": src,
                "dst": dst,
                "dp": dp,
                "in_port": in_port,
                "out_port": out_port,
            },
        )
        a["rules"] += 1
        a["bytes"] += byte_count
        a["packets"] += packet_count
        is_backup = getattr(stat, "cookie", 0) == backup_path.COOKIE
        # Refreshing a backup rule restarts its age but not its byte counter, so the counter alone
        # decides whether the rule is new.
        rk = (
            ip,
            dp.id,
            in_port,
            getattr(stat, "table_id", 0),
            getattr(stat, "cookie", 0),
            getattr(stat, "priority", None),
        )
        rp = getattr(self, "_canon_rule_prev", None)
        if rp is None:
            rp = self._canon_rule_prev = {}
        prior = rp.get(rk)
        rp[rk] = byte_count
        if prior is not None and byte_count >= prior:
            d = byte_count - prior
        else:
            last = self._canon_prev_t.get(ip)
            window = (now_mono - last) if last is not None else None
            if window is not None and duration_ns / 1e9 <= window + 0.5:
                d = byte_count  # rule (re)installed inside this interval
            else:
                d = 0
                a["valid"] = False  # unknown history -> re-baseline
        a["delta"] += d
        if is_backup:
            a["backup_bytes"] += d
        elif not a["primary"]:
            a["primary"] = True
            a["src"], a["dst"], a["in_port"], a["out_port"] = src, dst, in_port, out_port

    def _canon_emit(self, cursor, agg, ts, now_mono):
        """Store one rate per sensor, measured over at least SENSOR_RATE_WINDOW_S.

        A slow sensor sends only a few packets per second. Over a shorter time, one packet more or
        less would look like a change of its rate."""
        carry = getattr(self, "_canon_carry", None)
        if carry is None:
            carry = self._canon_carry = {}
        for ip, a in agg.items():
            last = self._canon_prev_t.get(ip)
            if not a["valid"]:
                carry.pop(ip, None)
                self._canon_prev_t[ip] = now_mono
                last = None
            elif (
                last is not None and now_mono - last < 0.8 * self.SENSOR_RATE_WINDOW_S
            ):  # 0.8: replies do not arrive at exactly equal intervals
                c = carry.setdefault(ip, {"delta": 0})
                c["delta"] += a["delta"]
                continue
            else:
                a["delta"] += carry.pop(ip, {"delta": 0})["delta"]
                self._canon_prev_t[ip] = now_mono
            rate, valid, anomaly = 0.0, False, False
            if last is not None and a["valid"]:
                td = now_mono - last
                if td >= 0.25:
                    cand = a["delta"] * 8.0 / td / 1000.0
                    if cand <= self._highest_believable_mbps() * 1000.0:
                        rate, valid = cand, True
                    else:
                        print(f"[CANON] {ip}: implausible {cand:.1f} kbps rejected")
            meta = a["meta"]
            if valid:
                anomaly = self._detect_sensor_spike(ip, rate)
                pre = ip in self._arbiter_escalated
                if a["primary"]:
                    self._update_sensor_flow_priority(
                        a["dp"],
                        a["src"],
                        a["dst"],
                        a["in_port"],
                        ip,
                        meta.get("priority", 0),
                        rate,
                        anomaly or pre,
                    )
            cursor.execute(
                """INSERT INTO flows (timestamp, switch_id, priority, input_port,
                   source_mac, destination_mac, output_port, packets, bytes, duration,
                   sensor_ip, sensor_id, sensor_type, sensor_class, slice_name,
                   normal_rate_kbps, observed_rate_kbps, rate_sample_valid, anomaly)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ts,
                    a["dp"].id,
                    -1,
                    a["in_port"],
                    a["src"],
                    a["dst"],
                    a["out_port"],
                    a["packets"],
                    a["bytes"],
                    a["rules"],
                    ip,
                    meta.get("sensor_id"),
                    meta.get("sensor_type"),
                    meta.get("sensor_class"),
                    meta.get("slice"),
                    meta.get("normal_rate_kbps", 0.0),
                    rate,
                    int(valid),
                    int(anomaly),
                ),
            )
