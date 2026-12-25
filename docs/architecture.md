# Architecture

This page shows how the programs work together. For the theory behind a single part, see
[How each module works](modules/README.md).

NET PULSE consists of independent programs. They exchange readings over UDP, OpenFlow messages with
the switches, and small JSON files in `runtime/<network>/`. Every JSON file is replaced in one step, so
no program ever reads half a file. Status and command files carry a time and are ignored once they are
too old. A program that stops can therefore not leave the others acting on outdated information.

```mermaid
flowchart LR
    SENS["Sensors"] -- "readings" --> SW["Switches"]
    SW -- "UDP 5002" --> HEAD["HEAD"]
    SW <-- "OpenFlow 1.3" --> CTRL["Controller"]
    HEAD <-- "commands,<br>confirmations" --> CTRL
    HEAD <-- "state,<br>predictions" --> PRED["Prediction worker"]
    HEAD --> DB1[("traffic_head.db<br>decisions.db")]
    CTRL --> DB2[("telemetry.db")]
    DB1 -- "read-only" --> DASH["Dashboard"]
    DB2 -- "read-only" --> DASH

    classDef program fill:#1d4ed8,stroke:#1d4ed8,color:#ffffff
    classDef data fill:#475569,stroke:#475569,color:#ffffff
    class HEAD,CTRL,PRED,DASH,SENS,SW program
    class DB1,DB2 data
```

The HEAD also sends sampling commands to the sensors. The table lists the files behind each arrow.

## Programs

| Program | Task | Writes |
| --- | --- | --- |
| Controller | forwarding, polling, backup path | `telemetry.db`, `adaptive_status.json`, `backup_path_status.json`, `topology_status.json`, `arbiter_ack.json` |
| HEAD | judges readings, correlates zones | `traffic_head.db`, `decisions.db`, `head/head_status.json`, `arbiter_status.json`, `arbiter_commands.json` |
| Sensors | send readings | acknowledgements of the commands they followed |
| Prediction worker | scores sensors once a second | `escalation_predictions.json` |
| Dashboard | reads all of the above | `incident_history.json`, commands of the Topology Extender |

## Networks

All three networks have five switches. The HEAD is a host in the same network.

| | net10 | net50 | net100 |
| --- | --- | --- | --- |
| Sensors | 10 | 50 | 100 |
| Controller port | 16636 | 16639 | 16638 |
| Started by | Mininet's command line | `network/lifecycle.py` | `network/lifecycle.py` |

The switches form a loop, which is what makes a backup path possible. Broadcasts would circle in it
forever, so the controller limits them to a spanning tree. Normal traffic uses every link.

## From a reading to a reaction

```mermaid
sequenceDiagram
    participant S as Sensor
    participant H as HEAD
    participant P as Prediction
    participant C as Controller
    participant W as Switches
    loop twice a second
        S->>H: reading
        H->>H: identity, limits, plausibility, history
    end
    loop every second
        H->>P: state of all sensors
        P->>H: risk (advice only)
        H->>H: evaluate hazard zones
        H->>C: command, valid for 10 s
    end
    C->>W: poll counters, change priorities
    C->>H: confirmation
    H->>S: sample faster, valid for 15 s
```

1. A sensor sends a JSON reading twice a second.
2. The HEAD checks the sender's address, the sequence number and the clock. It then applies the
   limits from `head_parameters.json` and looks for sensor faults: values that never change, jump
   impossibly fast, or flap. A fault is reported as such and not as a hazard.
3. Every sensor is followed over time, which separates a single outlier from a lasting, worsening or
   recurring problem.
4. Once a second the readings of each zone are combined:

   | Level | Evidence | Reaction |
   | --- | --- | --- |
   | WATCH | a warning | poll every 3 s |
   | ALERT | one critical sensor | poll every second, priority for the zone's sensors |
   | CRITICAL | several critical sensors | as ALERT |

   A level rises at once and falls one step per 30 seconds.
5. The HEAD writes the resulting command with an expiry time of 10 seconds and renews it every
   second. The controller checks it, applies it and confirms. If the command is missing, damaged or
   expired, the controller follows its own schedule.
6. Sensors in trouble can be sampled up to 50 times faster. Only a small share of all sensors may do
   this at the same time, and never for more than 15 seconds in a row. The extra packets are real
   traffic, so such a sensor can also show up as sending more than usual.

## Controller

`controller.py` holds the shared state. Each of its base classes covers one task:

| Module | Task |
| --- | --- |
| `forwarding.py` | learns hosts, installs rules with a queue and a priority per sensor class |
| `topology_events.py` | failing and returning switches, links and ports; the spanning tree |
| `polling.py`, `edf_scheduler.py` | which switch to ask for its counters, and when |
| `traffic_stats.py`, `sensor_rates.py` | turn counters into rates and find unusual traffic |
| `stats_replies.py` | joins long replies that arrive in parts |
| `backup_path.py`, `backup_routing.py` | when to use the backup path, and its rules |
| `sensor_identity.py` | which sensor is behind an address |
| `packet_in_guard.py` | keeps bursts of unknown packets from overloading the controller |
| `database.py` | stores events in batches, outside the event loop |

```mermaid
flowchart LR
    SW["Switches"] -- "packet without a rule" --> G["packet_in_guard"] --> F["forwarding"]
    SW -- "port and link changes" --> T["topology_events"]
    SW -- "counters" --> R["stats_replies"] --> ST["traffic_stats<br>sensor_rates"]
    T --> F
    T --> B["backup_routing"]
    ST --> P["polling<br>edf_scheduler"]
    ST --> B
    F -- "rules" --> OUT["Switches"]
    B -- "backup rules" --> OUT
    P -- "requests" --> OUT
    F --> DB["database"]
    ST --> DB
```

**Polling.** The interval is 5, 3 or 1 second, depending on the load of the watched links. It shortens
at once and lengthens in steps, with a margin and a waiting time so that it does not flap. Switches
with safety-critical sensors come first, and the others always keep a place.

**Backup path.** It activates after lasting congestion of the main link, or immediately if that link
fails, and is released some time after the main link is fine again. Its rules expire if the controller
stops renewing them.

## Predictions

`prediction/` trains two gradient-boosting models on simulated runs when the worker starts. One
estimates whether a sensor will become critical, the other how long that will take. Inputs outside
the training range are marked as unfamiliar. To measure both on new simulated runs:

```bash
python3 -m netpulse.prediction.models
```

A prediction influences one thing only: low confidence can keep a sensor from being sampled faster.
It cannot change a decision about a reading or the level of a zone.

## Starting and stopping

The `start` command first waits until the controller knows every link between switches, and then
introduces the sensors to the HEAD ten at a time. If all of them started at once, their address
requests alone would keep the controller busy for half a minute on the 100-sensor network.

`net50` and `net100` are built by `network/lifecycle.py`. It records the identity of every process,
switch and link it creates. When stopping, it removes only what still matches that record, so it cannot
damage another network on the same machine.

The Topology Extender shows the exact commands before it runs them. The extended configuration is kept
in `runtime/net10/extended_config/`; the files in `config/` never change, and `stop` removes everything
that was added.
