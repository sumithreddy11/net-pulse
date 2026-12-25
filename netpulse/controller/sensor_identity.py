"""Knows which sensor is behind a MAC or IP address.

Identities learned from traffic are stored in the database and survive a restart.
"""

import json
import os
import re
import time
from pathlib import Path

from netpulse import paths


class SensorIdentity:
    # Only accept a sensor from the MAC address its host number implies. The 10-sensor network
    # is open to new hosts (Topology Extender), so there an unknown MAC may claim a free sensor.
    strict_identity = paths.network() != "net10"

    def _identity_allowed(self, mac, ip):
        configured_ip = self.configured_mac_to_sensor.get(mac)
        if configured_ip is None:
            return not self.strict_identity
        return configured_ip == ip

    def _load_sensor_config(self):
        """Read the sensor registry again if it changed, e.g. after a topology extension."""
        path = Path(os.environ.get("SDN_SENSOR_CONFIG") or paths.config("sensors")).expanduser()
        try:
            version = (path, path.stat().st_mtime)
            if version == self._sensor_config_version:
                return
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[SENSOR] Configuration error: {exc}")
            return
        known = set(self.sensors)
        self.sensors, self.classes = config.get("sensors", {}), config.get("classes", {})
        self._sensor_config_version = version
        for ip in set(self.sensors) - known:
            self._register_configured_mac(ip)
        print(f"[SENSOR] {len(self.sensors)} sensors loaded from {path}")

    def _register_configured_mac(self, sensor_ip):
        """Mininet numbers MAC addresses like hosts: h10 (or s50h10) has 00:00:00:00:00:0a."""
        host = re.fullmatch(
            r"(?:s\d+)?h(\d+)", str(self.sensors[sensor_ip].get("host", "")).lower()
        )
        if host and 0 < int(host[1]) <= 255:
            mac = f"00:00:00:00:00:{int(host[1]):02x}"
            self.configured_mac_to_sensor[mac] = sensor_ip
            self.mac_to_sensor[mac] = sensor_ip

    def _learn_sensor_mapping(self, mac_address, ip_address, source="PACKET"):
        if not mac_address or not ip_address:
            return None

        if ip_address not in self.sensors:
            return None

        mac_address = str(mac_address).lower()

        # Reject malformed, zero, broadcast and multicast MACs
        # before changing runtime ownership or persistence state.
        if not self._valid_sensor_mac(mac_address):
            print(f"[SENSOR MAP] Rejected invalid MAC: {mac_address!r} ({source})")
            return None

        if self.strict_identity and not self._identity_allowed(mac_address, ip_address):
            print(f"[SENSOR MAP] Rejected inconsistent identity: {mac_address} -> {ip_address}")
            return None

        previous_ip = self.mac_to_sensor.get(mac_address)

        # Remove any previous runtime MAC owner of this sensor IP.
        previous_mac = next(
            (
                existing_mac
                for existing_mac, existing_ip in self.mac_to_sensor.items()
                if existing_ip == ip_address and existing_mac != mac_address
            ),
            None,
        )

        if previous_mac is not None:
            del self.mac_to_sensor[previous_mac]

        self.mac_to_sensor[mac_address] = ip_address

        mapping_key = (mac_address, ip_address)

        if previous_ip != ip_address or previous_mac is not None:
            # Invalidate stale persistence-cache entries whenever
            # this MAC or sensor IP changes ownership.
            self.persisted_sensor_mappings = {
                key
                for key in self.persisted_sensor_mappings
                if key[0] != mac_address and key[1] != ip_address
            }

            print(f"[SENSOR MAP] {mac_address} -> {ip_address} ({source})")

        if mapping_key not in self.persisted_sensor_mappings:
            if self._persist_sensor_mapping(mac_address, ip_address, source):
                self.persisted_sensor_mappings.add(mapping_key)

        return ip_address

    @staticmethod
    def _valid_sensor_mac(mac):
        try:
            parts = str(mac).lower().split(":")
            if len(parts) != 6 or any(len(x) != 2 for x in parts):
                return False
            octets = [int(x, 16) for x in parts]
            return (
                not all(x == 0 for x in octets)
                and not all(x == 255 for x in octets)
                and not (octets[0] & 1)
            )
        except (TypeError, ValueError):
            return False

    def _persist_sensor_mapping(self, mac, ip, source):
        mac = str(mac).lower()
        sensor = self.sensors.get(ip)

        if not sensor or not self._valid_sensor_mac(mac):
            return False

        sensor_id = sensor.get("sensor_id")
        if not sensor_id:
            return False

        conn = None
        try:
            conn = self._db_connect(10.0)
            now = time.time()

            conn.execute(
                "DELETE FROM sensor_mac_registry WHERE mac_address=? AND sensor_id!=?",
                (mac, sensor_id),
            )

            conn.execute(
                """
                INSERT INTO sensor_mac_registry
                (sensor_id, sensor_ip, mac_address,
                 first_seen, last_seen, source)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(sensor_id) DO UPDATE SET
                    sensor_ip=excluded.sensor_ip,
                    mac_address=excluded.mac_address,
                    last_seen=excluded.last_seen,
                    source=excluded.source
            """,
                (sensor_id, ip, mac, now, now, str(source)),
            )

            conn.commit()
            return True

        except Exception as exc:
            if conn:
                conn.rollback()
            print(f"[SENSOR MAP] Persistence failed: {exc!r}")
            return False

        finally:
            if conn:
                conn.close()

    def _restore_sensor_mappings(self):
        try:
            max_age = int(os.environ.get("SDN_SENSOR_MAC_MAX_AGE_S", "604800"))
            if max_age < 0:
                raise ValueError("must be non-negative")
        except (TypeError, ValueError) as exc:
            max_age = 604800
            print(f"[SENSOR MAP] Invalid SDN_SENSOR_MAC_MAX_AGE_S; using default 604800 ({exc})")

        now = time.time()
        restored = rejected = 0
        conn = None

        try:
            conn = self._db_connect(10.0)
            rows = conn.execute("""
                SELECT sensor_id, sensor_ip, mac_address, last_seen
                FROM sensor_mac_registry
            """).fetchall()

            # Detect ambiguous claims only among eligible records.
            # Expired or otherwise invalid rows must not block a
            # fresh, valid sensor identity during startup recovery.
            mac_claims = {}
            ip_claims = {}

            for sensor_id, ip, mac, last_seen in rows:
                normalized_mac = str(mac).lower()
                sensor = self.sensors.get(ip)

                eligible = (
                    sensor is not None
                    and sensor.get("sensor_id") == sensor_id
                    and self._valid_sensor_mac(normalized_mac)
                    and isinstance(last_seen, (int, float))
                    and 0 <= now - last_seen <= max_age
                )

                if not self._identity_allowed(normalized_mac, ip):
                    eligible = False

                if eligible:
                    mac_claims.setdefault(normalized_mac, set()).add((sensor_id, ip))
                    ip_claims.setdefault(ip, set()).add((sensor_id, normalized_mac))

            for sensor_id, ip, mac, last_seen in rows:
                sensor = self.sensors.get(ip)
                mac = str(mac).lower()

                valid = (
                    sensor is not None
                    and sensor.get("sensor_id") == sensor_id
                    and self._valid_sensor_mac(mac)
                    and isinstance(last_seen, (int, float))
                    and 0 <= now - last_seen <= max_age
                )

                # Reject every claimant when either side of the
                # MAC-to-sensor identity is ambiguous.
                if len(mac_claims.get(mac, set())) != 1:
                    valid = False

                if len(ip_claims.get(ip, set())) != 1:
                    valid = False

                if not self._identity_allowed(mac, ip):
                    valid = False

                # Never allow a recovered entry to steal a MAC
                # already assigned to a different runtime sensor.
                existing_runtime_ip = self.mac_to_sensor.get(mac)
                if existing_runtime_ip is not None and existing_runtime_ip != ip:
                    valid = False

                if valid:
                    # A valid persisted dynamic MAC supersedes the
                    # configured static fallback for the same sensor IP.
                    existing_ip_mac = next(
                        (
                            existing_mac
                            for existing_mac, existing_ip in self.mac_to_sensor.items()
                            if existing_ip == ip and existing_mac != mac
                        ),
                        None,
                    )

                    if existing_ip_mac is not None:
                        configured_owner = next(
                            (
                                configured_mac
                                for configured_mac, configured_ip in self.configured_mac_to_sensor.items()
                                if configured_ip == ip
                            ),
                            None,
                        )

                        if existing_ip_mac == configured_owner:
                            del self.mac_to_sensor[existing_ip_mac]
                        else:
                            valid = False

                if valid:
                    self.mac_to_sensor[mac] = ip
                    self.persisted_sensor_mappings.add((mac, ip))
                    restored += 1
                else:
                    rejected += 1

            print(
                f"[SENSOR MAP] Startup recovery: "
                f"restored={restored} rejected={rejected} "
                f"max_age_s={max_age}"
            )

        except Exception as exc:
            print(f"[SENSOR MAP] Startup recovery failed: {exc!r}")

        finally:
            if conn:
                conn.close()

        return restored

    def _sensor_ip_from_mac(self, mac_address):
        if not mac_address:
            return None

        mac_address = str(mac_address).lower()
        sensor_ip = self.mac_to_sensor.get(mac_address)

        if sensor_ip in self.sensors:
            return sensor_ip

        sensor_ip = self.configured_mac_to_sensor.get(mac_address)

        if sensor_ip in self.sensors:
            # Do not resurrect a static MAC when another runtime
            # MAC already owns this sensor IP.
            existing_owner = next(
                (
                    existing_mac
                    for existing_mac, existing_ip in self.mac_to_sensor.items()
                    if existing_ip == sensor_ip and existing_mac != mac_address
                ),
                None,
            )

            if existing_owner is not None:
                return None

            # Restore the static fallback only when unclaimed.
            self.mac_to_sensor[mac_address] = sensor_ip

            return sensor_ip

        return None

    def _get_sensor_by_ip(self, ip_address):
        if not ip_address:
            return None

        return self.sensors.get(ip_address)

    def _get_sensor_metadata(self, ip_address):
        sensor = self._get_sensor_by_ip(ip_address)

        if sensor is None:
            return {
                "sensor_id": None,
                "sensor_type": "UNKNOWN",
                "sensor_class": "UNKNOWN",
                "priority": 0,
                "slice": "UNKNOWN",
                "normal_rate_kbps": 0.0,
                "description": "",
            }

        sensor_class = sensor.get("class", "UNKNOWN")
        class_info = self.classes.get(sensor_class, {})

        return {
            "sensor_id": sensor.get("sensor_id"),
            "sensor_type": sensor.get("sensor_type", "UNKNOWN"),
            "sensor_class": sensor_class,
            "priority": sensor.get("priority", 0),
            "slice": class_info.get("slice", "UNKNOWN"),
            "normal_rate_kbps": sensor.get("normal_rate_kbps", 0.0),
            "description": sensor.get("description", ""),
        }
