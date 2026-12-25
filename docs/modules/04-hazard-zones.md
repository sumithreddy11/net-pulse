# 4. Hazard zones

**Purpose:** tell a real hazard from one broken probe, and make the network react to it.

## Theory

One sensor can be wrong. Several sensors that independently report the same danger are very unlikely to
be wrong together. This is called **voting** (k out of n) and is common in safety technology. Sensors
that guard against the same hazard form a zone, and a zone only becomes critical when at least two of
its sensors do.

Raising and lowering an alarm are treated differently. An alarm has to come at once. It should end
slowly, because a hazard that briefly dips below the limit is not over.

## Flow: one zone, once a second

```mermaid
flowchart TD
    A(["Latest decisions of the zone's sensors"]) --> B{"How many are<br>CRITICAL?"}
    B -- "2 or more" --> C["Evidence: CRITICAL"]
    B -- "1" --> D["Evidence: ALERT"]
    B -- "none" --> E{"Any WARNING?"}
    E -- yes --> F["Evidence: WATCH"]
    E -- no --> G["Evidence: NORMAL"]
    C --> H{"Compared with the<br>current level?"}
    D --> H
    F --> H
    G --> H
    H -- "higher or equal" --> I["Take it over at once"]
    H -- "lower for 30 s" --> J["Go down one step"]
    H -- "lower, but not yet 30 s" --> K["Keep the level"]
    I --> L["Write the command for the controller"]
    J --> L
    K --> L
```

## From the level to the network

| Level | Slowest polling | Priority for the zone's sensors |
| --- | --- | --- |
| `NORMAL` | the controller's own schedule | no |
| `WATCH` | every 3 s | no |
| `ALERT` | every second | yes |
| `CRITICAL` | every second | yes |

```mermaid
sequenceDiagram
    participant S as Sensor
    participant H as HEAD
    participant C as Controller
    participant W as Switches
    S->>H: critical reading
    H->>H: zone level rises to ALERT
    H->>C: command: poll every second, prioritise these sensors
    Note over H,C: valid for 10 s, renewed every second
    C->>W: polls every second, higher rule priority
    C->>H: confirmation
    S->>H: normal readings again
    H->>H: down one step after 30 s
    H->>C: command: back to the normal schedule
```

## What if something breaks

- **The HEAD stops.** Its last command expires after 10 seconds, and the controller returns to its own
  schedule. This is called **fail-safe**: silence never leaves the network in an unusual state.
- **The command file is damaged.** The controller checks every field and ignores doubtful commands.
- **A probe breaks.** Sensor faults do not count as evidence of a hazard.
- **A sensor falls silent.** Its last decision keeps counting for the zone, so an alarm does not vanish
  because the sensor was destroyed. The dashboard shows the sensor as offline.

## Early hint

A second check notices when several sensors of a zone start to rise together before any reaches a
limit: at least two sensors and at least 30 % of the zone. It is only shown and never changes a level.

## Try it

```bash
python3 -m netpulse net10 scenario SENSOR-006 critical    # zone rises to ALERT
python3 -m netpulse net10 scenario SENSOR-003 critical    # second sensor: CRITICAL
```

Both belong to the zone `rotating_equipment`. The Hazard zones page also lists every decision with its
reason.

## Files

| File | Task |
| --- | --- |
| `head/zone_correlation.py` | levels and the command for the controller |
| `head/zone_risk_correlator.py` | the early hint |
| `head/decision_log.py`, `core/decision_ledger.py` | history of decisions, reasons and outcomes |
| `core/adaptive_core.py` | the controller's check of a command |
| `config/<network>/arbiter.json` | zones and their members |

Previous: [HEAD](03-head.md) · [All modules](README.md) · Next: [Adaptive sampling](05-adaptive-sampling.md)
