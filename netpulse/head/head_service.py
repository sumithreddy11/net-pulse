#!/usr/bin/env python3
"""The HEAD: receives every sensor reading over UDP, checks it and decides what it means.

For each packet it verifies the sender's identity, applies the thresholds, looks for sensor
faults and follows the sensor over time. Once a second it publishes the state of all sensors,
correlates them by hazard zone and tells the controller how closely to watch the network.
"""

import argparse
import hashlib
import json
import math
import os
import signal
import socket
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from netpulse import paths
from netpulse.core import prediction_reader
from netpulse.core.files import read_json, write_json
from netpulse.head import (
    multi_reading,
    risk_ranking,
    rogue_sensor,
    root_cause,
    sensor_fault,
    status,
    temporal_investigator,
    zone_correlation,
    zone_risk_correlator,
)
from netpulse.head.decision_log import DecisionLog
from netpulse.head.sampling_rate_decider import SamplingRateDecider
from netpulse.head.storage import VALID_DECISIONS, Storage
from netpulse.head.thresholds import evaluate

STATUS_INTERVAL_S = 1.0
REVIEW_INTERVAL_S = 2.0
SUMMARY_INTERVAL_S = 5.0
RECEIVE_BUFFER = 8 * 1024 * 1024
MAX_SEQUENCE = 2**63 - 1


class ReceiveQueue:
    """How full the kernel's queue for our UDP port is, and whether it dropped packets."""

    def __init__(self, sock):
        self.port = f":{sock.getsockname()[1]:04X}"
        self.capacity = max(65536, sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF) // 4)
        self.congestion = 0.0
        self.drops = None

    def refresh(self):
        try:
            with open("/proc/self/net/udp", encoding="utf-8") as table:
                fields = next(f for f in map(str.split, table) if f[1].endswith(self.port))
            queued, drops = int(fields[4].split(":")[1], 16), int(fields[12])
        except (OSError, StopIteration, ValueError, IndexError):
            return
        dropped = self.drops is not None and drops > self.drops
        self.congestion = 1.0 if dropped else min(1.0, queued / self.capacity)
        self.drops = drops


def is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse_send_time(raw, received_ns):
    """The sender's monotonic clock as 20 digits. Optional: only used to measure latency."""
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw) != 20 or not (raw.isascii() and raw.isdigit()):
        raise ValueError("Invalid monotonic transmit timestamp")
    if not 0 < int(raw) <= received_ns:
        raise ValueError("Invalid monotonic timestamp ordering")
    return int(raw)


class Head:
    def __init__(self, args):
        self.args = args
        self.config = json.loads(Path(args.config).read_text())
        self.registry = json.loads(Path(args.sensor_config).read_text())["sensors"]
        self.profiles = self.config["sensors"]
        self.sensor_by_ip = {profile["ip"]: sid for sid, profile in self.profiles.items()}
        self.runtime = paths.runtime_dir()

        self.storage = Storage(args.db)
        self.newest = {sid: self.storage.latest(sid) for sid in self.profiles}
        self.decision_counts = self.storage.decision_counts()

        self.fault_history = sensor_fault.HistoryStore()
        self.investigator = temporal_investigator.TemporalInvestigator()
        self.recurrence = root_cause.RecurrenceTracker()
        self.rogues = rogue_sensor.RogueTracker()
        self.rate_decider = SamplingRateDecider()
        self.investigations = {}
        self.predictions = {}
        self.ranks = {}
        self.reviews = {"executions": 0, "errors": 0, "last_error": None}

        self.decision_by_ip = {}
        self.zone_risks = {}
        self.zones = self.commands = self.zone_risk = self.decision_log = None
        if args.zones_config:
            self._set_up_zones(json.loads(Path(args.zones_config).read_text()))

        self.received = self.accepted = self.rejected = 0
        self.last_status = self.last_review = 0.0
        self.last_summary = time.monotonic()
        self.stopping = False

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RECEIVE_BUFFER)
        self.sock.settimeout(0.25)
        self.sock.bind((args.bind, args.port))
        self.queue = ReceiveQueue(self.sock)

    def _set_up_zones(self, config):
        zones = config["zones"]
        self.zones = zone_correlation.ZoneCorrelator(zones, hold_s=config.get("hold_s", 30))
        self.commands = zone_correlation.CommandWriter(
            config["polling_floor"], config.get("command_ttl_s", 10), boot_id=str(uuid.uuid4())
        )
        self.zone_risk = zone_risk_correlator.ZoneRiskCorrelator(zones, self.sensor_by_ip)
        self.decision_log = DecisionLog(
            self.runtime / "decisions.db", self.runtime / "arbiter_ack.json"
        )
        print(f"[HEAD] Zone correlation: {len(zones)} zones", flush=True)
        uncovered = self.zones.uncovered_sensors(self.sensor_by_ip)
        if uncovered:
            print(f"[HEAD] Not in any zone: {', '.join(uncovered)}", flush=True)

    def run(self):
        print(f"[HEAD] Listening on {self.args.bind}:{self.args.port}", flush=True)
        print(f"[HEAD] Registered sensors: {len(self.profiles)}", flush=True)
        while not self.stopping:
            try:
                payload, address = self.sock.recvfrom(65535)
            except socket.timeout:
                pass
            else:
                self.handle_packet(payload, address[0])
            self.housekeeping()

    def handle_packet(self, payload, source_ip):
        received_ns, now = time.monotonic_ns(), time.time()
        digest = hashlib.sha256(payload).hexdigest()
        self.received += 1
        try:
            self.handle_message(payload, source_ip, digest, now, received_ns)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
            self.rejected += 1
            self.storage.add_rejected(now, source_ip, str(exc), digest)
            print(f"[HEAD REJECTED] source={source_ip} reason={exc}", flush=True)
            self.watch_for_rogue(source_ip, str(exc), now)

    def watch_for_rogue(self, source_ip, reason, now):
        if reason not in rogue_sensor.ROGUE_REASONS:
            return
        is_rogue, attempts = self.rogues.record_attempt(source_ip, now)
        if is_rogue:
            detail = f"{attempts} unauthorized attempts in {self.rogues.window_s:.0f}s: {reason}"
            self.storage.add_security_event(now, source_ip, "ROGUE_SENSOR_SUSPECTED", detail)
            print(f"[HEAD SECURITY] Rogue sensor suspected: {source_ip}, {detail}", flush=True)

    def check_identity(self, message, source_ip):
        sensor_id = message.get("sensor_id")
        if not isinstance(sensor_id, str) or sensor_id not in self.profiles:
            raise ValueError("Unknown sensor identity")
        if source_ip not in self.sensor_by_ip:
            raise ValueError("Unregistered source IP")
        if self.sensor_by_ip[source_ip] != sensor_id:
            raise ValueError("Sensor identity/source IP mismatch")
        if self.registry[source_ip]["sensor_id"] != sensor_id:
            raise ValueError("Sensor registry mismatch")
        return sensor_id

    def handle_message(self, payload, source_ip, digest, now, received_ns):
        message = json.loads(payload.decode("utf-8"))
        if not isinstance(message, dict):
            raise ValueError("Measurement payload must be a JSON object")
        if not isinstance(message.get("run_id"), str):
            raise ValueError("Invalid run UUID")
        run_id = str(uuid.UUID(message["run_id"]))
        scenario = message.get("scenario")
        if scenario is not None and not isinstance(scenario, str):
            raise ValueError("Invalid scenario")
        sensor_id = self.check_identity(message, source_ip)

        version = message.get("version")
        if type(version) is not int or version != self.config["protocol_version"]:
            raise ValueError("Unsupported protocol version")
        sequence = message.get("sequence")
        if type(sequence) is not int or not 0 <= sequence <= MAX_SEQUENCE:
            raise ValueError("Invalid sequence number")
        timestamp = message.get("timestamp")
        if not is_finite_number(timestamp):
            raise ValueError("Invalid timestamp")
        if abs(now - timestamp) > self.config["max_clock_skew_s"]:
            raise ValueError("Timestamp outside accepted clock window")
        sent_ns = parse_send_time(message.get("tx_monotonic_ns"), received_ns)

        profile = self.profiles[sensor_id]
        channels = None
        if "channels" in profile:
            channels = self.judge_channels(sensor_id, profile, message.get("readings"), now)
            decision, reason = channels["decision"], "All channels nominal"
            if channels["worst_channel"]:
                reason = f"Worst channel: {channels['worst_channel']}"
        else:
            if message.get("parameter") != profile["parameter"]:
                raise ValueError("Parameter mismatch")
            if message.get("unit") != profile["unit"]:
                raise ValueError("Unit mismatch")
            decision, reason = self.judge(sensor_id, profile, message.get("value"), now)

        validation = "ACCEPTED"
        if self.storage.is_duplicate(sensor_id, run_id, sequence):
            decision, reason, validation = "INVALID_DATA", "Duplicate sequence number", "REJECTED"
        else:
            last = self.storage.last_sequence(sensor_id, run_id)
            if last is not None and sequence < last:
                decision, reason = "INVALID_DATA", "Out-of-order sequence number"
                validation = "REJECTED"

        common = {
            "receive_epoch": now,
            "send_epoch": timestamp,
            "tx_monotonic_ns": sent_ns,
            "rx_monotonic_ns": received_ns,
            "source_ip": source_ip,
            "sensor_id": sensor_id,
            "run_id": run_id,
            "sequence": sequence,
            "scenario": scenario,
            "validation_status": validation,
            "udp_payload_bytes": len(payload),
            "payload_sha256": digest,
        }
        if channels is not None and validation == "ACCEPTED":
            worst = self.store_channels(common, profile, channels, message["readings"], now)
        else:
            worst = self.store_reading(common, message, decision, reason, now)

        self.decision_counts[decision] = self.decision_counts.get(decision, 0) + 1
        if validation == "REJECTED":
            self.rejected += 1
            return
        self.accepted += 1
        self.decision_by_ip[source_ip] = decision
        reading = (now, decision, worst["parameter"], worst["value_json"], worst["unit"])
        valid = reading if decision in VALID_DECISIONS else self.newest[sensor_id][1]
        self.newest[sensor_id] = (reading, valid)
        self.follow_up(sensor_id, decision, json.loads(worst["value_json"]), now)

    def judge(self, key, profile, value, now):
        """Threshold decision, replaced by a sensor fault if the value is not plausible."""
        decision, reason = evaluate(profile, value)
        if decision != "INVALID_DATA":
            fault, why = sensor_fault.check_plausibility(
                profile, key, value, now, self.fault_history
            )
            if fault:
                return fault, why
        return decision, reason

    def judge_channels(self, sensor_id, profile, readings, now):
        if not isinstance(readings, dict):
            raise ValueError("Multi-channel sensor requires a 'readings' object")
        results = multi_reading.evaluate_multi(profile, readings)
        for name, channel in profile["channels"].items():
            result = results["channels"][name]
            if result["decision"] == "INVALID_DATA":
                continue
            fault, why = sensor_fault.check_plausibility(
                channel, (sensor_id, name), readings.get(name), now, self.fault_history
            )
            if fault:
                result["decision"], result["reason"] = fault, why
        results["worst_channel"], results["decision"] = multi_reading.pick_worst(
            results["channels"]
        )
        return results

    def explain(self, common, decision, now, channel=None, pair_fault=None, dual_check=None):
        if decision == "NORMAL":
            return None, None
        return root_cause.classify(
            sensor_id=common["sensor_id"],
            decision=decision,
            channel=channel,
            fault=decision if decision.startswith("SENSOR_FAULT_") else None,
            pair_fault=pair_fault,
            dual_check=dual_check,
            validation_status=common["validation_status"],
            recurrence=self.recurrence,
            now=now,
        )

    def store_reading(self, common, message, decision, reason, now):
        cause, cause_reason = self.explain(common, decision, now)
        row = {
            **common,
            "parameter": message.get("parameter"),
            "value_json": json.dumps(message.get("value")),
            "unit": message.get("unit"),
            "decision": decision,
            "reason": reason,
            "cause": cause,
            "cause_reason": cause_reason,
        }
        self.storage.add_reading(**row)
        return row

    def store_channels(self, common, profile, channels, readings, now):
        """One row per channel. Returns the row of the channel that needs most attention."""
        rows = {}
        for name, channel in profile["channels"].items():
            result = channels["channels"][name]
            pair = (channel.get("dual_check") or {}).get("pair")
            pair_fault = channels["channels"].get(pair, {}).get("decision") if pair else None
            cause, cause_reason = self.explain(
                common, result["decision"], now, name, pair_fault, channels
            )
            rows[name] = {
                **common,
                "parameter": channel.get("parameter", name),
                "value_json": json.dumps(readings.get(name)),
                "unit": channel.get("unit"),
                "channel": name,
                "decision": result["decision"],
                "reason": result["reason"],
                "cause": cause,
                "cause_reason": cause_reason,
            }
            self.storage.add_reading(**rows[name])
        return rows[channels["worst_channel"] or next(iter(rows))]

    def follow_up(self, sensor_id, decision, value, now):
        """Track the sensor over time and sample it faster while it is in trouble."""
        investigation = self.investigator.investigate(sensor_id, now, decision, value)
        self.investigations[sensor_id] = investigation
        if not investigation.get("is_fault"):
            return
        prediction = self.predictions.get(sensor_id)
        confidence = 1.0
        if not self.args.ignore_predictions:
            confidence = prediction_reader.extract_confidence(prediction)
        try:
            self.rate_decider.evaluate(
                sensor_id,
                investigation.get("risk_score", 0.0),
                investigation.get("classification"),
                confidence,
                congestion=self.queue.congestion,
                now=now,
                total_sensors=len(self.profiles),
                prediction_id=(prediction or {}).get("prediction_id"),
            )
        except OSError as exc:  # the command could not be written; readings matter more
            print(f"[HEAD] Sampling command failed: {exc}", flush=True)

    def housekeeping(self):
        self.storage.commit()
        now = time.monotonic()
        if now - self.last_review >= REVIEW_INTERVAL_S:
            self.last_review = now
            self.review()
        if now - self.last_status >= STATUS_INTERVAL_S:
            self.last_status = now
            self.publish()
        if now - self.last_summary >= SUMMARY_INTERVAL_S:
            self.last_summary = now
            print(
                f"[HEAD SUMMARY] received={self.received} accepted={self.accepted} "
                f"rejected={self.rejected}",
                flush=True,
            )

    def review(self):
        now = time.time()
        self.queue.refresh()
        self.investigations.update(
            self.investigator.refresh_stale(now, self.config["offline_after_s"], self.profiles)
        )
        self.reviews["executions"] += 1
        try:
            self.predictions = prediction_reader.read_predictions()
            self.ranks = risk_ranking.rank(self.investigations, self.predictions)
            if self.zone_risk is not None:
                self.zone_risks = self.zone_risk.evaluate(self.investigations, now=now)
        except Exception as exc:  # advisory information only
            self.reviews["errors"] += 1
            self.reviews["last_error"] = repr(exc)
            print(f"[HEAD] Risk review failed: {exc!r}", flush=True)

    def publish(self):
        now = time.time()
        sensors = {
            sid: status.sensor_status(
                *self.newest[sid],
                self.config["offline_after_s"],
                now,
                self.investigations.get(sid),
                self.ranks.get(sid),
            )
            for sid in self.profiles
        }
        write_json(
            self.args.status,
            {
                "service": "HEAD",
                "simulation_only": self.config["simulation_only"],
                "updated_epoch": now,
                "sensor_count": len(sensors),
                "sensors": sensors,
                "decision_counts": self.decision_counts,
                "rate_tuning": self.rate_decider.tuning_snapshot(),
                "zone_risk_correlation": self.zone_risks,
                "scheduler_stats": {
                    **self.reviews,
                    "last_ranked_count": len(self.ranks),
                    "congestion": self.queue.congestion,
                    "capacity_available": 1.0 - self.queue.congestion,
                    "udp_cumulative_drops": self.queue.drops,
                },
            },
        )
        if self.zones is not None:
            self.publish_zones(sensors, now)

    def publish_zones(self, sensors, now):
        zones = self.zones.step(dict(self.decision_by_ip))
        command = self.commands.build(zones, now)
        write_json(self.runtime / "zones_status.json", {"updated_epoch": now, "zones": zones})
        write_json(self.runtime / "arbiter_commands.json", command)
        view = status.arbiter_status(
            sensors, self.profiles, zones, command, self.controller_interval(now)
        )
        write_json(self.runtime / "arbiter_status.json", view)
        self.decision_log.record(zones, command, now)
        self.decision_log.read_acknowledgement()

    def controller_interval(self, now):
        data = read_json(self.runtime / "adaptive_status.json") or {}
        return data.get("polling_interval") if now - data.get("updated_at", 0) <= 15 else None

    def request_stop(self, _signal=None, _frame=None):
        self.stopping = True

    def close(self):
        """Commit what is pending and publish a last status. Errors here must be visible."""
        try:
            self.storage.commit(force=True)
            self.publish()
        except Exception as exc:
            print(f"[HEAD] Shutdown finalization failed: {exc}", file=sys.stderr, flush=True)
            raise
        finally:
            self.sock.close()
            if self.decision_log is not None:
                self.decision_log.close()
            self.storage.close()
        print("[HEAD] Graceful shutdown complete", flush=True)


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=5002)
    parser.add_argument("--config", default=str(paths.config("head_parameters")))
    parser.add_argument(
        "--sensor-config",
        default=os.environ.get("SDN_SENSOR_CONFIG") or str(paths.config("sensors")),
    )
    parser.add_argument("--zones-config", default=str(paths.config("arbiter")), help="'' for none")
    parser.add_argument("--db", default=str(paths.head_db()))
    parser.add_argument("--status", default=str(paths.runtime_dir() / "head/head_status.json"))
    parser.add_argument(
        "--ignore-predictions",
        action="store_true",
        help="do not let prediction confidence influence the sampling rate",
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid UDP port")
    return args


def main():
    head = Head(parse_arguments())
    signal.signal(signal.SIGTERM, head.request_stop)
    signal.signal(signal.SIGINT, head.request_stop)
    try:
        head.run()
    finally:
        head.close()


if __name__ == "__main__":
    main()
