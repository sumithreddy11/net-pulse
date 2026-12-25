"""Where everything lives: the selected network, its configuration and its runtime files."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
NETWORKS = ("net10", "net50", "net100")


def network():
    """The network this process works for, from SDN_NETWORK (default: net10)."""
    name = os.environ.get("SDN_NETWORK", "net10").lower()
    if name not in NETWORKS:
        raise ValueError(f"SDN_NETWORK must be one of {', '.join(NETWORKS)}, not {name!r}")
    return name


def runtime_dir():
    """Folder for databases, status files and logs; SDN_RUNTIME_DIR overrides it."""
    override = os.environ.get("SDN_RUNTIME_DIR")
    return Path(override).expanduser() if override else ROOT / "runtime" / network()


def config(name, net=None):
    """config/<network>/<name>.json, or the version the Topology Extender made for this run."""
    extended = extended_config_dir() / f"{name}.json"
    if net is None and extended.exists():
        return extended
    return CONFIG_DIR / (net or network()) / f"{name}.json"


def extended_config_dir():
    return runtime_dir() / "extended_config"


def telemetry_db():
    return Path(os.environ.get("SDN_DB_PATH") or runtime_dir() / "telemetry.db").expanduser()


def head_db():
    return Path(
        os.environ.get("SDN_HEAD_DB_PATH") or runtime_dir() / "traffic_head.db"
    ).expanduser()
