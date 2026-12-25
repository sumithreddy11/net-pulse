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

## Files

| File | Task |
| --- | --- |
| `controller/backup_path.py` | decides when (no network code, easy to test) |
| `controller/backup_routing.py` | installs and removes the rules |
| `config/<network>/backup_path.json` | paths and limits |

Previous: [Adaptive polling](07-adaptive-polling.md) · [All modules](README.md) · Next: [Prediction](09-prediction.md)
