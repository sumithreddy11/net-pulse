#!/usr/bin/env python3
"""The SDN controller, a Ryu application for OpenFlow 1.3.

This class holds the settings and the shared state; each base class below covers one task.
"""

import json
import os
import sys
import time

from ryu.base import app_manager
from ryu.lib import hub
from ryu.ofproto import ofproto_v1_3

try:
    import psutil as _psutil
except ImportError:
    _psutil = None

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from netpulse import paths
from netpulse.controller.backup_routing import BackupRouting
from netpulse.controller.database import Database
from netpulse.controller.forwarding import Forwarding
from netpulse.controller.polling import Polling
from netpulse.controller.sensor_identity import SensorIdentity
from netpulse.controller.sensor_rates import SensorRates
from netpulse.controller.stats_replies import StatsReplies
from netpulse.controller.topology_events import TopologyEvents
from netpulse.controller.traffic_stats import TrafficStats
from netpulse.core import adaptive_core, arbiter_config


class TelemetryApp(
    SensorIdentity,
    Database,
    Polling,
    BackupRouting,
    TopologyEvents,
    Forwarding,
    TrafficStats,
    SensorRates,
    StatsReplies,
    app_manager.RyuApp,
):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    # Enable detailed per-packet console output when troubleshooting.
    DEBUG_PACKET_LOGS = False

    # After a topology change, broadcasts are held back until LLDP has found every link between
    # switches. Hosts simply repeat their ARP requests.
    FLOOD_SETTLE_SECONDS = 3.0

    # Longest wait for a database lock inside the event loop. A longer one would delay echo
    # replies, and switches then drop their connection.
    HANDLER_DB_TIMEOUT = 1.0
    _db_wal = False

    # The database writers store rows in batches.
    EVENT_QUEUE_MAXSIZE = 10000
    EVENT_BATCH_SIZE = 250
    EVENT_BATCH_INTERVAL = 0.25
    FLOW_LIFECYCLE_QUEUE_MAXSIZE = 10000
    FLOW_LIFECYCLE_BATCH_SIZE = 250
    FLOW_LIFECYCLE_BATCH_INTERVAL = 0.25

    # Longest time in seconds between two polls of a switch, by its sensors' importance.
    LOW_INTERVAL = 5
    MEDIUM_INTERVAL = 3
    HIGH_INTERVAL = 1

    # A sensor sending this many times more than its normal rate counts as an anomaly ...
    SPIKE_MULTIPLIER = 5.0

    # ... unless it is still below this rate.
    MIN_SPIKE_RATE_KBPS = 100.0

    def _write_mac_status(self):
        """Current host locations, for the dashboard."""
        adaptive_core.publish(
            paths.runtime_dir() / "mac_status.json",
            learned_macs=len(self.mac_locations),
            learn_events=self.mac_learn_events,
            macs={
                mac: {"switch": switch, "port": port}
                for mac, (switch, port) in sorted(self.mac_locations.items())
            },
        )

    def _write_topology_status(self):
        """The launcher starts the sensors once every link between switches is known."""
        adaptive_core.publish(
            paths.runtime_dir() / "topology_status.json", switch_links=len(self.topology_links) // 2
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.mac_to_port = {}
        self.mac_locations = {}
        self.mac_learn_events = 0
        self._write_mac_status()
        self.topology_links = set()
        self._write_topology_status()
        self.unavailable_ports = set()

        # Loop-free flooding state: ports known per switch (from OpenFlow
        # port-desc) and inter-switch ports excluded from flooding.
        self.switch_ports = {}
        self.flood_blocked_ports = set()
        self._topology_changed_at = time.time()
        self.flood_held_count = 0

        # MAC -> sensor IP association learned from Packet-In.
        # FlowStats contains MAC fields, not the original packet IP,
        # so this mapping lets flow records retain sensor identity.
        self.mac_to_sensor = {}
        self.persisted_sensor_mappings = set()
        self.configured_mac_to_sensor = {}

        self.datapaths = {}
        self._port_rates = {}
        self._port_rate_ts = {}
        self._backup = None
        self._edf_targets = {}  # dpid -> edf_scheduler.PollTarget
        self._edf_poll_budget = 4
        self._edf_tier_deadline_s = {
            "SAFETY_CRITICAL": self.HIGH_INTERVAL,
            "HIGH": self.MEDIUM_INTERVAL,
            "NORMAL": self.LOW_INTERVAL,
        }
        self._edf_class_map = {
            "SAFETY": "SAFETY_CRITICAL",
            "CONTROL": "SAFETY_CRITICAL",
            "CONDITION": "HIGH",
            "PROCESS": "HIGH",
            "ROUTINE": "NORMAL",
        }
        self._edf_switch_tier = {}

        self._adaptive = adaptive_core.AdaptiveState()
        config = self._adaptive.cfg
        self.link_capacity_mbps = config["link_capacity_mbps"]
        self.low_threshold = config["low_threshold"]
        self.high_threshold = config["high_threshold"]
        self.ADAPTIVE_SWITCH = config["switch"]
        self.ADAPTIVE_PORTS = set(config["ports"])
        self.polling_interval = self._adaptive.interval()
        self.maximum_rate_mbps = 0.0
        self.network_state = "LOW"

        self._arbiter_floor = None
        self._arbiter_escalated = set()
        self._arbiter_key = None
        self._arbiter_active_prev = False
        self._recovery_cfg = {"enabled": False, "hold_down_s": 5, "stagger_ms": 100}
        self._recovery_cfg.update(arbiter_config.load_config()["controlled_recovery"])
        if os.environ.get("SDN_CONTROLLED_RECOVERY") in ("0", "1"):
            self._recovery_cfg["enabled"] = os.environ["SDN_CONTROLLED_RECOVERY"] == "1"
        self._recovery_generation = 0  # bumped on every failure
        self._recovery_pending_gen = 0
        self._recovery_deadline = 0.0
        self._recovery_worker_active = False

        self.sensors = {}
        self.classes = {}
        self._sensor_config_version = None
        self._load_sensor_config()

        self.db_path = str(paths.telemetry_db())
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

        self._init_database()
        self._restore_sensor_mappings()

        self.previous_port_stats = {}

        # Pending OpenFlow multipart port-statistics replies.
        # Key: (switch_id, xid); values retain datapath identity.
        self._pending_port_stats_replies = {}
        self._expired_port_stats_replies = {}
        self._pending_flow_stats_replies = {}
        self._expired_flow_stats_replies = {}

        # Per-flow sensor history used by FlowStats.
        # Key: (sensor_ip, switch_id, src_mac, dst_mac, input_port)
        self.previous_flow_sensor_stats = {}

        # Current dynamic priority of sensor flows.
        # Key:
        #   (sensor_ip, switch_id, src_mac, dst_mac, input_port)
        self.sensor_flow_priorities = {}
        self.sensor_flow_cookie_metadata = {}

        # Require consecutive valid normal samples before restoring
        # an escalated sensor flow to normal priority.
        self.normal_flow_samples = {}
        self.NORMAL_SAMPLES_BEFORE_RESTORE = 3

        # Require consecutive low-rate samples before restoring an idle flow.
        self.idle_flow_samples = {}
        self.IDLE_SAMPLES_BEFORE_RESTORE = 3
        self._metrics_publish_interval_s = 5
        self._metrics_stopping = False
        self._flowmod_total = 0
        self._flowmod_interval_count = 0
        self._metrics_process = None

        if _psutil is not None:
            try:
                self._metrics_process = _psutil.Process(os.getpid())
                self._metrics_process.cpu_percent(interval=None)
            except Exception:
                self._metrics_process = None

        self.event_queue = hub.Queue(maxsize=self.EVENT_QUEUE_MAXSIZE)
        self.event_writer_thread = hub.spawn(self._event_writer)
        self._event_writer_stopped = False

        self.flow_lifecycle_queue = hub.Queue(maxsize=self.FLOW_LIFECYCLE_QUEUE_MAXSIZE)
        self.flow_lifecycle_writer_thread = hub.spawn(self._flow_lifecycle_writer)
        self._flow_lifecycle_writer_stopped = False
        self.metrics_thread = hub.spawn(self._metrics_monitor)

        self._monitor_stopping = False
        self.monitor_thread = hub.spawn(self._monitor)

        print()
        print("=" * 75)
        print("        SDN NETWORK TELEMETRY CONTROLLER")
        print("=" * 75)
        print("[SYSTEM] Telemetry controller started")
        print("[SYSTEM] OpenFlow version : 1.3")
        print("[SYSTEM] Database         :", self.db_path)
        print("[SYSTEM] Sensors loaded   :", len(self.sensors))
        print("[SYSTEM] Adaptive polling : ENABLED")
        print("[SYSTEM] Adaptive switch  :", f"s{self.ADAPTIVE_SWITCH}")
        print("[SYSTEM] Adaptive ports   :", sorted(self.ADAPTIVE_PORTS))
        print("[SYSTEM] Link capacity    :", f"{self.link_capacity_mbps:.0f} Mbps")
        print("[SYSTEM] Low threshold    :", f"{self.low_threshold:.1f}%")
        print("[SYSTEM] High threshold   :", f"{self.high_threshold:.1f}%")
        print("[SYSTEM] Initial interval :", f"{self.polling_interval} seconds")
        print("[SYSTEM] Spike threshold  :", f"{self.SPIKE_MULTIPLIER:.1f}x normal rate")
        print("=" * 75)
        print()

    def close(self):
        """Stop background tasks and flush queued events."""

        # Stop the telemetry monitor before closing the event writer.
        self._monitor_stopping = True
        self._metrics_stopping = True
        monitor = getattr(self, "monitor_thread", None)
        if monitor is not None and not getattr(monitor, "dead", False):
            hub.kill(monitor)
            hub.joinall([monitor])

        if not getattr(self, "_event_writer_stopped", True):
            self._event_writer_stopped = True
            writer = getattr(self, "event_writer_thread", None)

            if writer is not None and not getattr(writer, "dead", False):
                self.event_queue.put(None)
                hub.joinall([writer])
            elif writer is not None:
                print(
                    "[DATABASE] WARNING: Event writer has already exited; "
                    "queued events could not be flushed by this writer."
                )

        if not getattr(self, "_flow_lifecycle_writer_stopped", True):
            self._flow_lifecycle_writer_stopped = True
            writer = getattr(self, "flow_lifecycle_writer_thread", None)

            if writer is not None and not getattr(writer, "dead", False):
                self.flow_lifecycle_queue.put(None)
                hub.joinall([writer])
            elif writer is not None:
                print(
                    "[FLOW LIFECYCLE DATABASE] WARNING: Writer already "
                    "exited; queued records may not have been flushed."
                )

        super().close()

    def _emit_event(self, kind, subject, trigger, inputs=None, action=None, expected=None):
        """Add an entry to controller_events.jsonl, which the dashboard shows in its log."""
        event = {
            "ts": time.time(),
            "kind": kind,
            "subject": subject,
            "trigger": trigger,
            "inputs": inputs or {},
            "action": action,
            "expected_outcome": expected,
        }
        try:
            path = paths.runtime_dir() / "controller_events.jsonl"
            if path.exists() and path.stat().st_size > 1_000_000:
                path.replace(path.with_suffix(".jsonl.1"))
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, default=str) + "\n")
        except OSError as exc:
            print(f"[EVENTS] could not write {kind}: {exc}")

    def _send_flowmod(self, datapath, message):
        """Send a flow change and count it for the metrics."""
        datapath.send_msg(message)
        self._flowmod_total = getattr(self, "_flowmod_total", 0) + 1
        self._flowmod_interval_count = getattr(self, "_flowmod_interval_count", 0) + 1

    def _metrics_monitor(self):
        """Publish process and FlowMod metrics independently of polling."""
        interval = float(getattr(self, "_metrics_publish_interval_s", 5))
        previous = time.monotonic()

        while not getattr(self, "_metrics_stopping", False):
            hub.sleep(interval)

            if getattr(self, "_metrics_stopping", False):
                break

            now_mono = time.monotonic()
            elapsed = max(now_mono - previous, 1e-9)
            previous = now_mono
            flowmods = getattr(self, "_flowmod_interval_count", 0)
            self._flowmod_interval_count = 0
            cpu_percent = None
            rss_mb = None
            process = getattr(self, "_metrics_process", None)

            if process is not None:
                try:
                    cpu_percent = process.cpu_percent(interval=None)
                    rss_mb = process.memory_info().rss / (1024.0 * 1024.0)
                except Exception as exc:
                    print(f"[CTRL METRICS] Process sample unavailable: {exc!r}")
                    self._metrics_process = None

            published = adaptive_core.publish(
                paths.runtime_dir() / "ctrl_metrics.json",
                cpu_percent=cpu_percent,
                rss_mb=rss_mb,
                flowmod_rate=flowmods / elapsed,
                flowmod_total_last_interval=flowmods,
                publish_interval_s=interval,
                psutil_available=self._metrics_process is not None,
            )
            if not published:
                print("[CTRL METRICS] Publish failed")
