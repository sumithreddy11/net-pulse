"""Decides when to ask which switch for its counters, and follows commands from the HEAD."""

import math
import time

from ryu.lib import hub

from netpulse import paths
from netpulse.controller import edf_scheduler
from netpulse.core import adaptive_core
from netpulse.core.files import read_json


class Polling:
    def _update_adaptive_polling(self, rate_mbps):
        # Unavailable or invalid measurements must not become zero traffic.
        # A genuine finite 0.0 remains a valid measurement.
        try:
            if isinstance(rate_mbps, bool):
                raise ValueError("boolean is not a rate measurement")
            rate_mbps = float(rate_mbps)
            capacity_mbps = float(self.link_capacity_mbps)
        except (TypeError, ValueError, OverflowError):
            print("[ADAPTIVE] Invalid or unavailable rate/capacity; retaining last valid decision.")
            return

        if (
            not math.isfinite(rate_mbps)
            or rate_mbps < 0
            or not math.isfinite(capacity_mbps)
            or capacity_mbps <= 0
        ):
            print("[ADAPTIVE] Invalid or unavailable rate/capacity; retaining last valid decision.")
            return

        utilization = (rate_mbps / capacity_mbps) * 100.0

        state, interval = self._adaptive.update(utilization)
        state_changed = state != self.network_state

        self.maximum_rate_mbps = rate_mbps
        self.network_state = state
        self.polling_interval = interval

        # For the dashboard.
        adaptive_core.publish(
            paths.runtime_dir() / "adaptive_status.json",
            switch=self.ADAPTIVE_SWITCH,
            ports=sorted(self.ADAPTIVE_PORTS),
            rate_mbps=rate_mbps,
            capacity_mbps=self.link_capacity_mbps,
            utilization=utilization,
            state=state,
            polling_interval=interval,
            transitions=self._adaptive.transitions,
        )

        if not state_changed:
            return

        print()
        print("=" * 60)
        print("        ADAPTIVE TELEMETRY DECISION")
        print("=" * 60)
        print(f"Measured rate     : {rate_mbps:.2f} Mbps")
        print(f"Link capacity     : {self.link_capacity_mbps:.2f} Mbps")
        print(f"Utilization       : {utilization:.2f}%")
        print(f"Network state     : {state}")
        print(f"Polling interval  : {interval} seconds")
        print("=" * 60)
        print()

    def _effective_polling_interval(self):
        interval = self.polling_interval
        if self._arbiter_floor:
            interval = min(interval, self._arbiter_floor)
        return interval

    def _arbiter_refresh(self):
        """Read the HEAD's latest command. Any failure counts as "no command", because an
        exception here would end the polling loop."""
        try:
            self._arbiter_refresh_inner()
        except Exception as exc:
            self._arbiter_floor = None
            self._arbiter_escalated = set()
            self._arbiter_active_prev = False
            print(f"[ARBITER] refresh error ignored, native behaviour kept: {exc!r}")

    def _arbiter_refresh_inner(self):
        cmd = read_json(paths.runtime_dir() / "arbiter_commands.json")
        parsed = adaptive_core.validate_command(cmd, time.time())
        if parsed is None:
            cmd = None

        if cmd:
            self._arbiter_floor, self._arbiter_escalated = parsed
        else:
            self._arbiter_floor = None
            self._arbiter_escalated = set()
        active = bool(self._arbiter_floor or self._arbiter_escalated)

        key = (cmd.get("boot"), cmd.get("seq")) if cmd else None
        if cmd and key != self._arbiter_key:
            adaptive_core.publish(
                paths.runtime_dir() / "arbiter_ack.json",
                boot=cmd.get("boot"),
                seq=cmd.get("seq"),
                state="applied",
                applied_at=time.time(),
                polling_floor_s=self._arbiter_floor,
                escalate_ips=sorted(self._arbiter_escalated),
            )
            self._arbiter_key = key
            if active:
                print(
                    f"[ARBITER] applied command #{cmd.get('seq')}: "
                    f"floor={self._arbiter_floor} "
                    f"escalate={sorted(self._arbiter_escalated)}"
                )
        elif not cmd and self._arbiter_active_prev:
            self._arbiter_key = None
            adaptive_core.publish(
                paths.runtime_dir() / "arbiter_ack.json",
                boot=None,
                seq=None,
                state="expired",
                applied_at=time.time(),
                polling_floor_s=None,
                escalate_ips=[],
            )
            self._emit_event(
                "ARBITER_FAILSAFE_REVERT",
                "controller",
                "Arbiter command expired or disappeared while overrides were active",
                {},
                "Reverted to controller-native adaptive polling and priorities",
                "Normal operation without arbiter input",
            )
            print("[ARBITER] command expired - fail-safe revert to native behaviour")
        self._arbiter_active_prev = active

    def _edf_learn_switch_tier(self, dpid, sensor_ip):
        """A switch is as important as the most important sensor connected to it."""
        sensor = self.sensors.get(sensor_ip)
        if not sensor:
            return
        tier = self._edf_class_map.get(sensor.get("class"), "NORMAL")
        tier_rank = {"SAFETY_CRITICAL": 0, "HIGH": 1, "NORMAL": 2}
        current = self._edf_switch_tier.get(dpid)
        if current is None or tier_rank[tier] < tier_rank[current]:
            self._edf_switch_tier[dpid] = tier

    def _edf_select_datapaths(self, now):
        """The switches to poll in this round, at most _edf_poll_budget."""
        live_dpids = set(self.datapaths.keys())
        for dpid in list(self._edf_targets):
            if dpid not in live_dpids:
                del self._edf_targets[dpid]
        for dpid in live_dpids:
            tier = self._edf_switch_tier.get(dpid, "NORMAL")
            deadline_s = self._edf_tier_deadline_s[tier]
            t = self._edf_targets.get(dpid)
            if t is None:
                self._edf_targets[dpid] = edf_scheduler.PollTarget(
                    id=f"sw{dpid}", sensor_class=tier, deadline_s=deadline_s, last_polled_at=now
                )
            else:
                t.sensor_class = tier
                t.deadline_s = deadline_s
        if not self._edf_targets:
            return []
        sched = edf_scheduler.EDFScheduler(list(self._edf_targets.values()), self._edf_poll_budget)
        polled_ids = set(sched.tick(now))
        return [
            dp for dpid, dp in self.datapaths.items() if self._edf_targets[dpid].id in polled_ids
        ]

    def _monitor(self):
        """Poll the switches at fixed points in time. A shorter interval takes effect at once,
        and after a long delay the missed rounds are skipped, not caught up."""
        next_due = time.monotonic()
        while not self._monitor_stopping:
            t0 = time.monotonic()
            effective = self._effective_polling_interval()
            for datapath in self._edf_select_datapaths(t0):
                self._request_stats(datapath)

            self._write_mac_status()
            self._load_sensor_config()
            self._arbiter_refresh()

            current_interval = self._effective_polling_interval()

            if time.monotonic() - next_due > effective:
                next_due = time.monotonic() + current_interval
            else:
                next_due = next_due + effective
            last_arbiter = time.monotonic()
            while not self._monitor_stopping:
                now = time.monotonic()
                interval_now = self._effective_polling_interval()
                next_due = min(next_due, t0 + interval_now)
                remaining = next_due - now
                if remaining <= 0:
                    break
                hub.sleep(min(0.25, remaining))
                if time.monotonic() - last_arbiter >= 1.0:
                    self._load_sensor_config()
                    self._arbiter_refresh()
                    last_arbiter = time.monotonic()

    def _request_stats(self, datapath):
        parser = datapath.ofproto_parser
        ofproto = datapath.ofproto

        flow_request = parser.OFPFlowStatsRequest(datapath)

        datapath.send_msg(flow_request)

        port_request = parser.OFPPortStatsRequest(datapath, 0, ofproto.OFPP_ANY)

        datapath.send_msg(port_request)
