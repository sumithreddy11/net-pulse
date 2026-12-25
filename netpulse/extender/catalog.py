"""The sensor types that can be added: config/sensor_catalog.json.

A new type needs only an entry in that file. Each entry holds the measurement limits, the
traffic rate, the plausibility limits and the known problems of that kind of sensor.
"""

import json
from pathlib import Path

from netpulse import paths

REQUIRED_FIELDS = {"sensor_class", "bandwidth_kbps", "channel"}


def load(path=None):
    path = Path(path) if path else paths.CONFIG_DIR / "sensor_catalog.json"
    catalog = json.loads(path.read_text())
    for kind, profile in catalog.items():
        missing = REQUIRED_FIELDS - set(profile)
        if missing:
            raise ValueError(f"{path.name}: {kind} lacks {', '.join(sorted(missing))}")
    return catalog


def get(catalog, kind):
    if kind not in catalog:
        raise KeyError(f"unknown sensor type {kind!r}; known types: {', '.join(sorted(catalog))}")
    return catalog[kind]
