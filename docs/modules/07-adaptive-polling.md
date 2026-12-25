# 7. Adaptive polling

**Purpose:** know what happens in the network without spending too much effort on asking.

## Theory

Switches count packets and bytes, but only report them when asked. Asking is called **polling**. Often
means a current picture and more load, rarely means the opposite. So the interval follows the
situation: a quiet network is asked every 5 seconds, a busy one every second.

To avoid flapping, the interval gets shorter at once and longer only slowly. That is **hysteresis**.

When several switches are due and not all fit into one round, the order matters. **Earliest deadline
first** (EDF) takes the one that has waited longest beyond its limit. Here, EDF works inside importance
levels: switches with safety-critical sensors always come first, and every lower level that is waiting
keeps one place, so nobody is forgotten.

## Flow: one round

```mermaid
flowchart TD
    A(["Round starts"]) --> B["Which switches are past<br>their deadline?"]
    B --> C["Choose up to 4:<br>important first, one place<br>kept for each lower level"]
    C --> D["Ask for rule and port counters"]
    D --> E["Join replies that arrive in parts"]
    E --> F["Rate = change of the counter / time"]
    F --> G["Load of the watched links"]
    G --> H{"Load?"}
    H -- "below 20 %" --> I["LOW: 5 s"]
    H -- "20 to 70 %" --> J["MEDIUM: 3 s"]
    H -- "above 70 %" --> K["HIGH: 1 s"]
    I --> L{"Shorter interval<br>asked by the HEAD?"}
    J --> L
    K --> L
    L -- yes --> M["Use the HEAD's interval"]
    L -- no --> N["Use the own interval"]
    M --> A
    N --> A
```

## Numbers

| Setting | Value |
| --- | --- |
| Speeding up | at once |
| Slowing down | one step after at least 10 s, and 3 percentage points below the limit |
| Deadline of a switch with safety or control sensors | 1 s |
| Deadline with condition or process sensors | 3 s |
| Deadline with only routine or unknown sensors | 5 s |
| Switches per round | at most 4 |

The interval sets how often a round starts. The deadlines decide which switches are asked in it.

## From counters to rates

A rate is the difference between two counter values divided by the time between them. Three things can
spoil it, and each is handled:

| Problem | Solution |
| --- | --- |
| A switch restarted, so its counter is smaller than before | start again and give no rate this time |
| A reply arrived late | use the switch's own clock when it is available |
| The result is higher than the link can carry | discard it and average over a longer time |

Each sensor is counted only where it enters the network. Its packets cross several switches and would
otherwise be counted several times.

## Files

| File | Task |
| --- | --- |
| `core/adaptive_core.py` | LOW, MEDIUM, HIGH and the check of HEAD commands |
| `controller/polling.py` | the polling loop |
| `controller/edf_scheduler.py` | which switch is next |
| `controller/traffic_stats.py`, `sensor_rates.py` | rates of ports, rules and sensors |
| `controller/stats_replies.py` | joins long replies |
| `config/<network>/adaptive.json` | limits and watched ports |

Previous: [Forwarding](06-forwarding.md) · [All modules](README.md) · Next: [Backup path](08-backup-path.md)
