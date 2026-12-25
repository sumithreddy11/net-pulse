# 2. Sensors

**Purpose:** produce believable readings, including the ways in which real sensors fail.

## Theory

A test network is only useful if it can go wrong on purpose. Every simulated sensor has a normal value
and random noise around it. A **scenario** then changes its behaviour: a real hazard, a broken probe or
a bad connection. The HEAD is not told about it. The message does contain the scenario name, but only
to be stored for later comparison, never to make a decision.

Readings travel over **UDP**, which neither repeats lost packets nor keeps their order. That suits
sensors, because a new reading is worth more than an old one that arrives late. It also means that the
receiver has to notice gaps, repeats and wrong order, so every message carries a sequence number.

## Flow: one sensor

```mermaid
flowchart TD
    A(["Start"]) --> B["Read own profile: normal value, limits, unit"]
    B --> C{"New scenario<br>command?"}
    C -- yes --> D["Switch scenario and confirm"]
    C -- no --> E{"Should this packet<br>be left out?"}
    D --> E
    E -- "yes, simulated gap" --> H["Count up the sequence number"]
    E -- no --> F["Compute value plus noise"]
    F --> G["Send JSON to the HEAD over UDP"]
    G --> H
    H --> I["Wait for the current interval<br>0.5 s, or less if the HEAD asked"]
    I --> C
```

## Scenarios

| Scenario | What the sensor does |
| --- | --- |
| `normal` | normal value with noise |
| `warning`, `critical` | a value beyond the warning or critical limit |
| `drift` | moves slowly and reaches its first limit after 45 seconds |
| `stuck` | always exactly the same value |
| `intermittent` | loses 30 % of its packets |
| `invalid` | sends something that is not a measurement |
| `benign_transition` | short harmless jumps of 15 % that should not raise an alarm |
| `boundary_just_below_warning`, `boundary_just_above_warning` | stays 2 % beside the limit |
| `sensor_restart`, `firmware_update` | falls silent for a while |

## What a message looks like

```json
{
  "version": 1,
  "sensor_id": "SENSOR-006",
  "run_id": "0b4c...",
  "sequence": 128,
  "timestamp": 1767000000.12,
  "parameter": "temperature",
  "value": 35.4,
  "unit": "C",
  "scenario": "normal",
  "tx_monotonic_ns": "00000001234567890123"
}
```

## Good to know

- Scenario times count in seconds and not in packets. A sensor in trouble is sampled faster and would
  otherwise also fail faster.
- With `SDN_FAULT_FRACTION=0.2`, a random fifth of the sensors gets a fault. The plan is saved in
  `runtime/<network>/runs/` before the start, as an independent record of what was simulated.

## Try it

```bash
python3 -m netpulse net10 scenario SENSOR-006 drift
```

Watch SENSOR-006 on the Sensors page climb towards its limit.

## Files

| File | Task |
| --- | --- |
| `sensors/sender.py` | the program that runs on every sensor host |
| `sensors/measurements.py` | builds one message |
| `sensors/scenarios.py` | what each scenario does |
| `sensors/scenario_plan.py` | chooses the faulty sensors of a run |

Previous: [Network](01-network.md) · [All modules](README.md) · Next: [HEAD](03-head.md)
