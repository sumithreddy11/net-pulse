"""Loads arbiter.json: hazard zones, polling floors and monitored links."""

import json
import os

from netpulse import paths

LEVELS = ["NORMAL", "WATCH", "ALERT", "CRITICAL"]


def _num(v, lo, hi):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and lo <= v <= hi


def sanitize_config(cfg):
    """Repair what is repairable, drop what is not, and RECORD every problem in
    cfg['config_warnings'] (shown by the service/dashboard).  Never raises.
    A broken zone is dropped (its sensors are simply not correlated); it never
    stops the arbiter and never fabricates an anomaly."""
    warn = []
    names = cfg.get("sensor_names") if isinstance(cfg.get("sensor_names"), dict) else {}
    cfg["sensor_names"] = names
    zones, seen = {}, {}
    raw = cfg.get("zones")
    if not isinstance(raw, dict):
        warn.append("zones is not an object; no hazard zones active")
        raw = {}
    for zn, zc in raw.items():
        sens = zc.get("sensors") if isinstance(zc, dict) else None
        if (
            not isinstance(sens, list)
            or not sens
            or not all(isinstance(i, str) and i for i in sens)
        ):
            warn.append("zone %r dropped: 'sensors' must be a non-empty list of IP strings" % zn)
            continue
        if len(set(sens)) != len(sens):
            warn.append("zone %r: duplicate sensors removed" % zn)
            sens = list(dict.fromkeys(sens))
        zc = dict(zc)
        zc["sensors"] = sens
        cc = zc.get("critical_count", 2)
        if not _num(cc, 1, 1000) or int(cc) != cc:
            warn.append("zone %r: critical_count %r invalid, using 2" % (zn, cc))
            cc = 2
        if cc > len(sens):
            warn.append("zone %r: critical_count %d > %d sensors, clamped" % (zn, cc, len(sens)))
            cc = len(sens)
        zc["critical_count"] = int(cc)
        unknown = [i for i in sens if names and i not in names]
        if unknown:
            warn.append("zone %r references sensors without a name entry: %s" % (zn, unknown))
        for i in sens:
            seen.setdefault(i, []).append(zn)
        zones[zn] = zc
    cfg["zones"] = zones
    pf = cfg.get("polling_floor") if isinstance(cfg.get("polling_floor"), dict) else {}
    cfg["polling_floor"] = {k: v for k, v in pf.items() if k in LEVELS and _num(v, 1, 60)}
    if cfg["polling_floor"] != pf:
        warn.append("polling_floor entries outside [1,60]s or unknown level ignored")
    for key, default, lo, hi in (
        ("command_ttl_s", 10, 1, 3600),
        ("hold_s", 30, 0, 86400),
        ("poll_seconds", 2.0, 0.2, 60),
        ("correlation_window_s", 30, 1, 3600),
        ("pipeline_stale_s", 15, 1, 3600),
    ):
        if not _num(cfg.get(key, default), lo, hi):
            warn.append("%s=%r invalid, using %s" % (key, cfg.get(key), default))
            cfg[key] = default
    if not isinstance(cfg.get("links"), list):
        cfg["links"] = []
    cfg["links"] = [
        l for l in cfg["links"] if isinstance(l, dict) and {"label", "switch", "port"} <= set(l)
    ]
    silence = cfg.get("silence")
    if not isinstance(silence, dict):
        warn.append("silence is not an object; safe defaults used")
        silence = {}

    canonical = silence.get("per_sensor_reporting_interval_s", {})
    if not isinstance(canonical, dict):
        warn.append(
            "silence.per_sensor_reporting_interval_s must be an object; "
            "no per-sensor silence contracts enabled"
        )
        canonical = {}

    valid_intervals = {}
    for ip, interval in canonical.items():
        if not isinstance(ip, str) or not ip.strip():
            warn.append("silence reporting contract with invalid sensor key ignored")
            continue
        if not _num(interval, 0.1, 86400):
            warn.append("silence reporting interval for %r invalid; entry ignored" % ip)
            continue
        valid_intervals[ip] = float(interval)

    silence["per_sensor_reporting_interval_s"] = valid_intervals
    cfg["silence"] = silence

    cfg["config_warnings"] = warn
    return cfg


def load_config():
    """arbiter.json, repaired where needed. Never raises: see cfg["config_warnings"]."""
    path = os.environ.get("SDN_ARBITER_CONFIG") or paths.config("arbiter")
    problems, cfg = [], None
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as exc:
        problems.append("%s unreadable (%s); empty defaults in use" % (path, exc))
    if not isinstance(cfg, dict):
        cfg = {}
    for key in ("silence", "predictive", "slo", "controlled_recovery"):
        if not isinstance(cfg.get(key), dict):
            cfg[key] = {}
    sanitize_config(cfg)
    cfg["config_warnings"] = problems + cfg["config_warnings"]
    return cfg
