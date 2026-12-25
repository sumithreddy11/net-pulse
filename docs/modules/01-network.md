# 1. Network

**Purpose:** build a realistic network on one computer, start everything in the right order and
remove it again without a trace.

## Theory

In a classic network every switch decides for itself. In a **software-defined network** the decisions
move to a controller, and the switches only follow its rules. Mininet makes this testable on one
computer: every host is a separate Linux network namespace with its own address, and the switches are
real Open vSwitch switches.

A reliable network needs a second way to its destination. That creates a **loop**, and a broadcast
would circle in a loop forever. The controller solves this, see [Forwarding](06-forwarding.md).

## The 10-sensor network

```mermaid
flowchart TB
    S1["s1"] --- S2["s2"]
    S1 --- S3["s3"]
    S1 --- S4["s4"]
    S2 -- "backup, 100 Mbit/s" --- S5["s5"]
    S3 == "main link, 100 Mbit/s" === S5
    S3 --- H1["Sensors 1, 2"]
    S4 --- H3["Sensors 3, 4"]
    S5 --- H5["Sensors 5 to 10"]
    S5 --- HEAD["HEAD"]
```

## The 50- and 100-sensor networks

```mermaid
flowchart TB
    HEAD["HEAD"] --- C["Core s1"]
    C --- D1["Distribution s2"] --- A1["Access s3"]
    C --- D2["Distribution s4"] --- A2["Access s5"]
    C == "main link" === A1
    C == "main link" === A2
    A1 --- X["First half of the sensors"]
    A2 --- Y["Second half of the sensors"]
```

## Flow: start and stop

```mermaid
flowchart TD
    A(["network command"]) --> B["Start the controller"]
    B --> C["Create switches, hosts and links"]
    C --> D(["start command"])
    D --> E["Set up four queues on every switch port"]
    E --> F["Start HEAD, predictions and dashboard"]
    F --> G{"Does the controller<br>know every link?"}
    G -- "not yet" --> G
    G -- yes --> H["Introduce sensors to the HEAD,<br>ten at a time"]
    H --> I["Start all sensors"]
    I --> J(["Running"])
    J --> K(["stop command"])
    K --> L["Stop programs"]
    L --> M["Remove only what this run created"]
```

## Step by step

1. `network` starts the controller first, so that the switches find it immediately.
2. `start` attaches four bandwidth queues to every port.
3. It waits until the controller has found every link between switches. Earlier, broadcasts are held
   back and sensors could not find the HEAD.
4. Each sensor host sends one ping to the HEAD, ten hosts at a time. A hundred at once would flood the
   controller with address requests.
5. The sensors start. One seed is printed, and the same seed repeats the same simulated values.
6. For `net50` and `net100`, every process, switch and link is recorded with its identity when it is
   created. Stopping compares against that record and never touches anything else.

## Queues

| Queue | For | Guaranteed | Maximum |
| --- | --- | --- | --- |
| 0 | critical: safety and control sensors | 25 Mbit/s | 100 Mbit/s |
| 1 | high: condition monitoring | 15 Mbit/s | 70 Mbit/s |
| 2 | standard: process sensors | 10 Mbit/s | 50 Mbit/s |
| 3 | routine, and all unknown traffic | 5 Mbit/s | 30 Mbit/s |

## Files

| File | Task |
| --- | --- |
| `launcher.py` | the commands `network`, `start`, `status`, `scenario` and `stop` |
| `network/topology_10.py`, `topology_scaled.py` | the two network layouts |
| `network/lifecycle.py`, `lifecycle_safety.py` | building and safely removing the larger networks |
| `network/qos.py` | the four queues |
| `network/profiles.py` | addresses, names and ports of each network |

[All modules](README.md) · Next: [Sensors](02-sensors.md)
