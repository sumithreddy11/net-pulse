"""Moves sensor traffic to the backup path and back; backup_path.py decides when."""

import os

from netpulse import paths
from netpulse.controller import backup_path
from netpulse.core import adaptive_core


class BackupRouting:
    def _backup_path_tick(self):
        try:
            if self._backup is None:
                self._backup = backup_path.BackupPath(
                    os.environ.get("SDN_BACKUP_PATH_CONFIG") or str(paths.config("backup_path"))
                )
            bp = self._backup
            cfg = bp.maybe_reload()
            if not cfg or not cfg.get("enabled"):
                if bp.active:
                    self._backup_remove(bp.cfg or {"cookie": backup_path.COOKIE})
                    bp.force_standby()
                    print("[BACKUP] disabled while active: backup flows removed, primary restored")
                self._backup_publish(bp)
                return
            prim = cfg["primary"]
            vals = [
                self._port_rates.get((prim["switch"], p))
                for p in (prim.get("ports") or [prim["port"]])
            ]
            vals = [v for v in vals if v is not None]
            decision = bp.update(max(vals) if vals else None)
            if decision == "ACTIVATE":
                util_str = f"{bp.last_util:.1f}" if bp.last_util is not None else "n/a"
                print(
                    f"[BACKUP] primary {prim.get('name')} congested ({util_str} %): activating backup path {cfg.get('backup_name')}"
                )
                self._backup_install(cfg)
                bp.last_refresh = bp.clock()
            elif decision == "DEACTIVATE":
                util_str = f"{bp.last_util:.1f}" if bp.last_util is not None else "n/a"
                print(
                    f"[BACKUP] primary {prim.get('name')} relieved ({util_str} %): removing backup flows, fail-back to primary"
                )
                self._backup_remove(cfg)
            elif bp.refresh_due():
                self._backup_install(cfg)
                bp.last_refresh = bp.clock()
            self._backup_publish(bp)
        except Exception as e:
            print("[BACKUP] error (ignored, forwarding unaffected):", e)

    def _backup_link_event(self, switch_id, port_no, down, reason=""):
        if self._backup is None:
            self._backup_path_tick()
        bp = self._backup
        cfg = bp and bp.maybe_reload()
        if not cfg or not cfg.get("enabled"):
            return
        prim = cfg["primary"]
        ports = prim.get("ports") or [prim["port"]]
        if switch_id != prim["switch"] or port_no not in ports:
            return
        if not hasattr(self, "_backup_down_ports"):
            self._backup_down_ports = set()
        (self._backup_down_ports.add if down else self._backup_down_ports.discard)(port_no)
        print(f"[BACKUP] primary s{switch_id} port {port_no} {'DOWN' if down else 'UP'} ({reason})")
        bp.set_link(bool(self._backup_down_ports), f"s{switch_id}:{port_no} {reason}")
        self._backup_path_tick()  # act immediately, do not wait for the next poll

    def _backup_install(self, cfg):
        for spec in backup_path.flow_specs(cfg):
            dp = self.datapaths.get(spec["switch"])
            if dp is None:
                print(f"[BACKUP] switch {spec['switch']} not connected; skipping hop")
                continue
            p = dp.ofproto_parser
            m = dict(spec["match"])
            match = p.OFPMatch(**m)
            actions = []
            if spec.get("queue") is not None:
                actions.append(p.OFPActionSetQueue(spec["queue"]))
            actions.append(p.OFPActionOutput(spec["out"]))
            inst = [p.OFPInstructionActions(dp.ofproto.OFPIT_APPLY_ACTIONS, actions)]
            dp.send_msg(
                p.OFPFlowMod(
                    datapath=dp,
                    cookie=cfg["cookie"],
                    priority=cfg["priority"],
                    hard_timeout=int(cfg["flow_hard_timeout_s"]),
                    match=match,
                    instructions=inst,
                )
            )

    def _backup_remove(self, cfg):
        for dp in list(self.datapaths.values()):
            o, p = dp.ofproto, dp.ofproto_parser
            dp.send_msg(
                p.OFPFlowMod(
                    datapath=dp,
                    cookie=cfg.get("cookie", backup_path.COOKIE),
                    cookie_mask=0xFFFFFFFFFFFFFFFF,
                    table_id=o.OFPTT_ALL,
                    command=o.OFPFC_DELETE,
                    out_port=o.OFPP_ANY,
                    out_group=o.OFPG_ANY,
                    match=p.OFPMatch(),
                )
            )

    def _backup_publish(self, bp):
        adaptive_core.publish(paths.runtime_dir() / "backup_path_status.json", **bp.status())

    def _backup_reinstall_after_invalidate(self, reason):
        # The non-strict DELETE on (in_port, eth_src, eth_dst) above also removes the
        # more specific backup-path rules. Re-install them at once while ACTIVE
        # (same switch message order: delete first, then add) instead of waiting
        # for the periodic refresh.
        try:
            bp = getattr(self, "_backup", None)
            if bp is not None and bp.active and bp.cfg and bp.cfg.get("enabled"):
                self._backup_install(bp.cfg)
                bp.last_refresh = bp.clock()
                print(f"[BACKUP] re-installed after flow invalidation ({reason})")
        except Exception as e:
            print("[BACKUP] re-install after invalidation failed:", e)
