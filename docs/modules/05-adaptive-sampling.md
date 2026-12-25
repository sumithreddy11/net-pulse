# 5. Adaptive sampling

**Purpose:** get more readings from sensors in trouble without overloading the network.

## Theory

Sampling everything fast wastes bandwidth. Sampling everything slowly misses details exactly when they
matter. So the rate should follow the risk. The danger is a vicious circle: many sensors speed up,
the network fills, packets are lost, and more sensors look unhealthy. Three limits prevent that: a
**confirmation** before the start, a **fixed number of places**, and a **time limit**.

## Flow: a sensor in trouble

```mermaid
flowchart TD
    A(["New reading of a sensor in trouble"]) --> B["Risk x prediction confidence"]
    B --> C{"Risky twice<br>in a row?"}
    C -- no --> Z["Keep 0.5 s"]
    C -- yes --> D{"Cooldown over and<br>HEAD not congested?"}
    D -- no --> Z
    D -- yes --> E{"Free place for<br>this speed?"}
    E -- yes --> G["Sample faster"]
    E -- no --> F{"Higher risk than the<br>weakest fast sensor?"}
    F -- no --> Z
    F -- yes --> F2["Slow the weakest one down"] --> G
    G --> H["Command file: interval, valid for 15 s"]
    H --> I["Sensor applies and confirms it"]
    I --> J{"Risk gone, or<br>15 s over?"}
    J -- no --> I
    J -- yes --> K["Back to 0.5 s, pause of 5 s"]
```

## How fast

| Condition | Interval | At most this share of all sensors |
| --- | --- | --- |
| escalating and risk at least 0.6 | 10 ms | 8 % |
| risk at least 0.75 | 20 ms | 15 % |
| risk at least 0.5 | 50 ms | 25 % |
| otherwise | 500 ms | no limit |

At least one place exists for every speed, even in the 10-sensor network.

## Good to know

- **It learns carefully.** If few of the last bursts turned out to be justified, the risk needed for a
  start rises from 0.5 up to 0.65 at most. If most were justified, it falls again.
- **The prediction can only slow down.** Its confidence, between 0.5 and 1, is multiplied with the risk.
  Without a prediction the factor is 1, so a missing model never prevents faster sampling.
- **It ends by itself.** The sensor returns to 0.5 s when the command expires, even without the HEAD.
- **The extra packets are real traffic.** A fast sensor can therefore also appear as "sending more than
  usual".

## Files

| File | Task |
| --- | --- |
| `head/sampling_rate_decider.py` | the decision |
| `core/sampling_rate_control.py` | the command, and the sensor's side of it |
| `core/command_channel.py` | numbered commands with confirmations |

Previous: [Hazard zones](04-hazard-zones.md) · [All modules](README.md) · Next: [Forwarding](06-forwarding.md)
