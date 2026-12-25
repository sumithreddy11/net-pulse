"""Congestion-aware backup-path activation (pure logic, no Ryu imports).

When the primary link into the HEAD switch stays congested, sensor telemetry
(UDP to HEAD) crossing that link is steered onto an idle backup path with
explicit high-priority flows on every hop. Bulk traffic stays on the primary.
Hysteresis: activate after `activate_hold_s` above `activate_util_pct`;
release after `release_hold_s` below `deactivate_util_pct` once active for
`min_active_s`. Flows carry a hard timeout and are refreshed while active, so
they expire by themselves if the controller stops (fail-safe)."""

import json
import os
import time

COOKIE = 0xB8C0  # marks the rules of the backup path
STANDBY, ACTIVE = "STANDBY", "ACTIVE"


def load(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    for k in ("activate_util_pct", "deactivate_util_pct", "capacity_mbps"):
        cfg[k] = float(cfg[k])
    if not 0 < cfg["deactivate_util_pct"] < cfg["activate_util_pct"] <= 100:
        raise ValueError("need 0 < deactivate < activate <= 100")
    return cfg


def flow_specs(cfg):
    """Every (switch, match, queue, out) the backup path needs."""
    out = []
    for s in cfg["sensors"]:
        for h in s["hops"]:
            match = dict(
                in_port=h["in_port"],
                eth_type=0x0800,
                ip_proto=17,
                eth_src=s["mac"],
                eth_dst=cfg["head_mac"],
                udp_dst=cfg["telemetry_udp_port"],
            )
            out.append(
                dict(
                    switch=h["switch"],
                    match=match,
                    queue=s.get("queue"),
                    out=h["out"],
                    sensor=s["sensor"],
                )
            )
    return out


class BackupPath:
    def __init__(self, path, clock=time.monotonic):
        self.path, self.clock = path, clock
        self.cfg, self._mtime = None, None
        self.state, self.since = STANDBY, None
        self._above_since = self._below_since = None
        self.last_refresh = None
        self.activations = 0
        self.last_util = None
        self.events = []
        self.link_down = False  # hard failure of a monitored primary port
        self.link_down_since = None
        self.link_events = []

    def maybe_reload(self):
        try:
            m = os.path.getmtime(self.path)
        except OSError:
            self.cfg = None
            return None
        if m != self._mtime:
            try:
                self.cfg, self._mtime = load(self.path), m
            except (ValueError, KeyError, json.JSONDecodeError):
                self.cfg = None  # invalid config => inert
        return self.cfg

    @property
    def active(self):
        return self.state == ACTIVE

    def set_link(self, down, detail=""):
        """Hard link state of the monitored primary (OpenFlow port status)."""
        down = bool(down)
        if down != self.link_down:
            self.link_down = down
            self.link_down_since = time.time() if down else None
            self.link_events.append(
                dict(
                    ts=time.time(),
                    mono=time.monotonic(),
                    event="LINK_DOWN" if down else "LINK_UP",
                    detail=detail,
                )
            )
            self.link_events = self.link_events[-20:]

    def update(self, rate_mbps, now=None):
        """Returns 'ACTIVATE', 'DEACTIVATE' or None."""
        now = self.clock() if now is None else now
        c = self.cfg
        if self.link_down:
            # Hard failure: activate immediately (no utilisation hold) and never
            # release while the primary is down. Fail-back after recovery uses
            # the normal release hysteresis below.
            self._above_since = self._below_since = None
            if self.state == STANDBY:
                self.state, self.since = ACTIVE, now
                self.activations += 1
                self.events.append(
                    dict(ts=time.time(), event="ACTIVATE", util=self.last_util, reason="link_down")
                )
                return "ACTIVATE"
            return None
        try:
            util = float(rate_mbps) / c["capacity_mbps"] * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            return None  # no valid measurement: hold state
        if util < 0 or util != util:
            return None
        self.last_util = util
        if self.state == STANDBY:
            self._below_since = None
            if util >= c["activate_util_pct"]:
                self._above_since = self._above_since or now
                if now - self._above_since >= c["activate_hold_s"]:
                    self.state, self.since, self._above_since = ACTIVE, now, None
                    self.activations += 1
                    self.events.append(dict(ts=time.time(), event="ACTIVATE", util=round(util, 1)))
                    return "ACTIVATE"
            else:
                self._above_since = None
            return None
        self._above_since = None
        if util <= c["deactivate_util_pct"]:
            self._below_since = self._below_since or now
            if (
                now - self._below_since >= c["release_hold_s"]
                and now - self.since >= c["min_active_s"]
            ):
                self.state, self.since, self._below_since = STANDBY, now, None
                self.events.append(dict(ts=time.time(), event="DEACTIVATE", util=round(util, 1)))
                return "DEACTIVATE"
        else:
            self._below_since = None
        return None

    def refresh_due(self, now=None):
        now = self.clock() if now is None else now
        return self.active and (
            self.last_refresh is None or now - self.last_refresh >= self.cfg["refresh_s"]
        )

    def force_standby(self):
        if self.active:
            self.events.append(
                dict(ts=time.time(), event="DEACTIVATE", util=self.last_util, reason="disabled")
            )
        self.state, self.since, self._above_since, self._below_since = (
            STANDBY,
            self.clock(),
            None,
            None,
        )

    def status(self):
        c = self.cfg or {}
        return dict(
            enabled=bool(c.get("enabled")),
            state=self.state,
            primary=(c.get("primary") or {}).get("name"),
            backup=c.get("backup_name"),
            primary_util_pct=None if self.last_util is None else round(self.last_util, 2),
            activate_util_pct=c.get("activate_util_pct"),
            deactivate_util_pct=c.get("deactivate_util_pct"),
            activations=self.activations,
            link_state="DOWN" if self.link_down else "UP",
            link_down_since=self.link_down_since,
            link_events=self.link_events[-10:],
            rerouted_sensors=[s["sensor"] for s in c.get("sensors", [])] if self.active else [],
            events=self.events[-10:],
            updated_at=time.time(),
        )
