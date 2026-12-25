# 3. HEAD

**Purpose:** receive every reading, decide whether it can be trusted and what it means.

## Theory

A single limit ("above 85 °C is critical") is not enough. It cannot tell a hot machine from a loose
wire. The HEAD therefore asks four questions about every reading, one after the other:

1. **Identity:** does it really come from this sensor?
2. **Limits:** is the value itself dangerous?
3. **Plausibility:** could a working sensor produce this value? Real measurements always carry a little
   noise and cannot change arbitrarily fast. A value that never moves points to a dead probe.
4. **History:** is the problem new, lasting, growing or coming back?

## Flow: one reading

```mermaid
flowchart TD
    A(["UDP packet"]) --> B{"Valid message from the<br>registered address?"}
    B -- no --> R["Reject and store the reason"]
    R --> R2{"3 times in 30 s from an<br>unauthorised sender?"}
    R2 -- yes --> R3["Security event:<br>suspected rogue sensor"]
    B -- yes --> C["Compare with the limits"]
    C --> D{"Plausible?"}
    D -- no --> E["SENSOR_FAULT:<br>stuck, jumping or flapping"]
    D -- yes --> F["NORMAL, WARNING<br>or CRITICAL"]
    E --> G{"Repeated or late<br>sequence number?"}
    F --> G
    G -- yes --> H["Store as REJECTED,<br>do not use"]
    G -- no --> I["Store with the likely cause"]
    I --> J["Follow the sensor over time"]
    J --> K{"In trouble?"}
    K -- yes --> L["Adaptive sampling"]
    K -- no --> M(["Next packet"])
    L --> M
```

## Sensor faults

| Fault | Recognised by | Likely cause |
| --- | --- | --- |
| `STUCK` | the last 6 samples barely differ | probe blocked or disconnected |
| `IMPLAUSIBLE_RATE` | changes faster than physically possible | wiring, interference |
| `CHATTER` | a state changes too often within a few seconds | worn contact |

The allowed ranges are different for each sensor and stand in `config/<network>/head_parameters.json`.
The rate limit adapts to the sampling speed. Noise does not shrink when samples are closer together, so
a fixed limit would make faster sampling itself look like a fault.

## Following a sensor over time

| Class | Meaning | Basic risk |
| --- | --- | --- |
| `NORMAL` | no problem | 0.0 |
| `RECOVERING` | the problem just ended | 0.05 |
| `TRANSIENT` | a new problem, shorter than 10 s | 0.1 |
| `PERSISTENT` | lasts at least 10 s | 0.5 |
| `INTERMITTENT` | began at least twice within 120 s | 0.6 |
| `ESCALATING` | the value keeps moving while in trouble | 0.8 |

Up to 0.3 is added for the duration and up to 0.2 for the slope. The slope is that of a straight line
fitted through the last 10 values (least squares), so a single outlier hardly affects it.

## What happens regularly

| Every | Task |
| --- | --- |
| 1 s | publish the state of all sensors, evaluate the [hazard zones](04-hazard-zones.md), command the controller |
| 2 s | look for silent sensors, read predictions, order sensors by urgency |
| 5 s silence | a sensor counts as `OFFLINE` |

Rows are written to SQLite in batches of 50 or every half second. One commit per packet could not keep
up with 100 sensors.

## Two readings that must agree

A sensor with several channels can name a partner for a safety-critical channel. If one is critical and
its partner is normal, the result is `UNCONFIRMED_CRITICAL`: visible, but no full alarm. The code
supports this, but the sensors of the three included networks all have one channel.

## Try it

```bash
python3 -m netpulse net10 scenario SENSOR-001 stuck
```

After a few seconds the sensor shows `SENSOR_FAULT_STUCK`, and its hazard zone stays calm.

## Files

| File | Task |
| --- | --- |
| `head/head_service.py` | receives packets and calls everything below |
| `head/thresholds.py` | limits |
| `head/sensor_fault.py` | stuck, jumping and flapping sensors |
| `head/temporal_investigator.py` | history and risk |
| `head/root_cause.py` | likely cause in plain words |
| `head/rogue_sensor.py` | senders that are not registered |
| `head/storage.py` | database |

Previous: [Sensors](02-sensors.md) · [All modules](README.md) · Next: [Hazard zones](04-hazard-zones.md)
