# How each module works

One page per module. Every page explains the idea behind the module, shows its flow, lists the exact
numbers it uses and names the files to read.

```mermaid
flowchart TB
    N["1 Network"] --> S["2 Sensors"] --> H["3 HEAD"] --> Z["4 Hazard zones"]
    H --> A["5 Adaptive sampling"]
    H --> P["9 Prediction"]
    Z --> POL["7 Adaptive polling"]
    Z --> F["6 Forwarding"]
    POL --> B["8 Backup path"]
    F --> B
    N --> X["10 Topology Extender"]
    H --> D["11 Dashboard"]
    POL --> D
```

| | Module | Question it answers | Code |
| --- | --- | --- | --- |
| 1 | [Network](01-network.md) | What is simulated, and how does it start and stop safely? | `netpulse/network/`, `launcher.py` |
| 2 | [Sensors](02-sensors.md) | Where do the readings come from? | `netpulse/sensors/` |
| 3 | [HEAD](03-head.md) | Is this reading genuine, and what does it mean? | `netpulse/head/` |
| 4 | [Hazard zones](04-hazard-zones.md) | Is it a real hazard or one broken probe? | `netpulse/head/zone_correlation.py` |
| 5 | [Adaptive sampling](05-adaptive-sampling.md) | Which sensors should report faster? | `netpulse/head/sampling_rate_decider.py` |
| 6 | [Forwarding](06-forwarding.md) | How does a packet find its way? | `netpulse/controller/forwarding.py` |
| 7 | [Adaptive polling](07-adaptive-polling.md) | How often should the switches be asked? | `netpulse/controller/polling.py` |
| 8 | [Backup path](08-backup-path.md) | What happens when a link fails or is full? | `netpulse/controller/backup_path.py` |
| 9 | [Prediction](09-prediction.md) | Will this sensor become critical, and when? | `netpulse/prediction/` |
| 10 | [Topology Extender](10-topology-extender.md) | How does the network grow while running? | `netpulse/extender/` |
| 11 | [Dashboard](11-dashboard.md) | How do people see all of this? | `netpulse/dashboard/` |

For the big picture, start with the [architecture](../architecture.md).

## Words used on these pages

| Word | Meaning |
| --- | --- |
| **SDN** | Software-defined networking: switches only forward, and a central program tells them how |
| **Controller** | That central program. Here it is written with the Ryu framework |
| **OpenFlow** | The protocol between the controller and the switches |
| **Rule** (flow entry) | "Packets that look like this go out there, in this queue, with this priority" |
| **Packet-in** | A switch has no rule for a packet and asks the controller |
| **HEAD** | The service that receives and judges all sensor readings |
| **Zone** | A group of sensors that guard against the same hazard |
| **Hysteresis** | Switching back later than switching on, so that a value near a limit does not flap |
