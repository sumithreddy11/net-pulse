# 8. Backup path

**Purpose:** keep readings flowing when the main link is full or broken.

## Theory

Normal routing takes the shortest path, even if that path is full. The backup path adds
**traffic engineering**: sensor readings move to a longer but free path, while everything else stays.

Two cases need two reactions. A **failed link** is certain, so the change happens immediately. A
**full link** may only be a short peak, so the load must stay high for a few seconds first. The way back
is slower still, because moving traffic back and forth causes more trouble than waiting.

## Flow

```mermaid
stateDiagram-v2
    [*] --> STANDBY
    STANDBY --> ACTIVE: main link fails (at once)
    STANDBY --> ACTIVE: load at least 45 % for 6 s
    ACTIVE --> ACTIVE: renew the rules every 20 s
    ACTIVE --> STANDBY: link works, load at most 25 % for 15 s, and active for at least 30 s
```

```mermaid
flowchart TB
    S["Sensors 1 and 2"] --> S3["s3"]
    S3 == "main path" ==> S5["s5"]
    S3 -. "backup" .-> S1["s1"] -. "backup" .-> S2["s2"] -. "backup" .-> S5
    S5 --> H["HEAD"]
```

*The paths in the 10-sensor network. In the larger ones, the backup leads through the distribution
switches, and all sensors use it.*

## Step by step

1. Every polling round measures the load of the main link. A failed port is reported by the switch
   itself, without waiting for the next round.
2. On activation, the controller installs one rule per sensor on every switch of the backup path. The
   rules match only sensor readings (UDP port 5002).
3. Their priority is 220. That is above the normal rules (101 to 107) and above those of sensors in
   trouble (201 to 207), so every listed sensor moves.
4. While active, the rules are renewed every 20 seconds. Each expires after 60 seconds, so they vanish
   by themselves if the controller stops.
5. Once the main link has been fine for long enough, the rules are deleted and the normal ones apply
   again.

## Good to know

- The backup rules use the queue for critical traffic.
- Changing a sensor's priority replaces only its normal rule. Its backup rule stays in place.
- The settings are read again while running. `"enabled": false` in `backup_path.json` switches the
  backup path off.

## Try it

In the Mininet terminal of `net10`:

```
link cs3 cs5 down
link cs3 cs5 up
```

"Show backup path" on the Topology page draws it, and the Adaptive polling page shows its state.

## Live test results

One sensor was set to critical while other traffic filled part of the main link: about half with 100
sensors, about a third with 10. Its readings were recorded at the sensor and again at the HEAD. "Old" is
the earlier priority of 120, below that of sensors in trouble; "new" is 220.

| | 100 sensors, old | 100 sensors, new | 10 sensors, new |
| --- | --- | --- | --- |
| Sensors listed for the backup path | 100 | 100 | 2 |
| Critical sensor, main link (packets in 5 s) | 400 | **0** | **0** |
| Critical sensor, backup path (packets in 5 s) | 0 | **364** | **376** |
| Readings lost (about 5.5 s) | 0 of 438 | 0 of 424 | 0 of 422 |
| Slowest reading | 82 ms | **0.6 ms** | **0.9 ms** |

- The gain is a shorter delay. No reading was lost with the old priority either.
- After the overload, the 100-sensor network went back to the main link by itself.
- With 50 sensors, the main link was cut instead: all 50 kept reporting, during the failure and after
  the repair.

These are single runs on one virtual machine, so the delays are a rough guide. The "100 sensors, new" run
used the shipped settings. The other two switched to the backup path at 20 % load instead of 45 %, because
the test machine could not always hold a higher load.

## Files

| File | Task |
| --- | --- |
| `controller/backup_path.py` | decides when (no network code, easy to test) |
| `controller/backup_routing.py` | installs and removes the rules |
| `config/<network>/backup_path.json` | paths and limits |

Previous: [Adaptive polling](07-adaptive-polling.md) · [All modules](README.md) · Next: [Prediction](09-prediction.md)
