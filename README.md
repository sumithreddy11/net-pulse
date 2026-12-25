# NET PULSE

[![tests](https://github.com/sumithreddy11/net-pulse/actions/workflows/tests.yml/badge.svg)](https://github.com/sumithreddy11/net-pulse/actions/workflows/tests.yml)
[![licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)

**A software-defined network that watches its own sensors and reacts when something is wrong.**

NET PULSE simulates an industrial site with 10, 50 or 100 sensors in [Mininet](https://mininet.org),
steers their traffic with an OpenFlow controller, and shows what is happening on a live dashboard. When
readings look dangerous, the network looks closer: it checks that area more often, gives its packets
priority and samples the affected sensors faster. When a link fails or is overloaded, readings move to
a backup path.

![Dashboard overview](docs/images/overview.png)

**Contents:** [Features](#features) · [Architecture](#architecture) · [How it works](#how-it-works) ·
[Modules](#modules) · [Setup](#setup) · [Run](#run) · [Tests](#tests) · [Limits](#limits)

## Features

| | |
| --- | --- |
| **Judges every reading** | Checks who sent it, applies the limits, and recognises sensors that are stuck, jumping or flapping |
| **Tells a hazard from a broken probe** | A hazard zone only becomes critical when several of its sensors agree |
| **Reacts by itself** | A zone in trouble is watched more closely and its packets get priority. If the HEAD stops, the network returns to normal |
| **Keeps data moving** | Four queues separate critical from routine traffic, and a backup path takes over when a link is full or fails |
| **Looks ahead** | Two small models estimate whether a sensor will become critical, and when. They advise and never decide |
| **Grows while running** | The Topology Extender adds switches and sensors to the live 10-sensor network |

| Hazard zones | Topology |
| --- | --- |
| ![Hazard zones](docs/images/zones.png) | ![Topology in 3D](docs/images/topology.png) |

## Architecture

```mermaid
flowchart TB
    SENS["<b>Sensors</b><br>10, 50 or 100, simulated"]
    SW["<b>Switches</b> (Open vSwitch)<br>4 queues per port, 2 paths"]
    HEAD["<b>HEAD</b><br>checks readings, finds faults,<br>evaluates hazard zones"]
    PRED["<b>Prediction worker</b><br>risk, time to critical"]
    CTRL["<b>Controller</b> (Ryu)<br>routing, polling, backup path"]
    DASH["<b>Dashboard</b><br>live state, incidents, 3D topology"]

    SENS -- "1 readings" --> SW
    SW -- "2 delivered by UDP" --> HEAD
    HEAD -- "3 watch closer,<br>prioritise" --> CTRL
    HEAD <-- "state, advice" --> PRED
    CTRL -. "4 rules and queues" .-> SW
    HEAD -. "5 sample faster" .-> SENS
    HEAD --> DASH
    CTRL --> DASH
    PRED --> DASH

    classDef measure fill:#0f766e,stroke:#0f766e,color:#ffffff
    classDef transport fill:#1d4ed8,stroke:#1d4ed8,color:#ffffff
    classDef decide fill:#b45309,stroke:#b45309,color:#ffffff
    classDef see fill:#6d28d9,stroke:#6d28d9,color:#ffffff
    class SENS measure
    class SW transport
    class HEAD,PRED,CTRL decide
    class DASH see
```

Green measures, blue transports, orange decides and purple shows. Steps 1 to 5 form a closed loop: the
network measures, decides, changes its own behaviour (dashed arrows) and measures again. Every program runs on its own, so if one stops, the others continue.
More in [docs/architecture.md](docs/architecture.md).

## How it works

### 1. From a reading to a decision

```mermaid
flowchart LR
    A["Sensor sends<br>a reading"] --> B{"Genuine?"}
    B -- no --> X["Reject and log"]
    B -- yes --> C{"Plausible?"}
    C -- no --> F["Sensor fault<br>repair the probe"]
    C -- yes --> D{"Within<br>limits?"}
    D -- yes --> N["Normal"]
    D -- no --> W["Warning or<br>critical"]
    W --> Z["Hazard zone:<br>do others agree?"]
```

### 2. From a decision to a reaction

```mermaid
flowchart LR
    W["WATCH<br>a warning"] --> W1["Poll every 3 s"]
    A["ALERT<br>1 critical sensor"] --> A1["Poll every second"] --> A2["Priority for<br>the zone"]
    C["CRITICAL<br>2 or more agree"] --> A1
    A2 --> R["Calm again:<br>down one level per 30 s"]
    W1 --> R
```

### 3. When a link fails

```mermaid
flowchart LR
    A["Switch reports<br>a broken link"] --> B["Delete the rules<br>that used it"] --> C["Backup path<br>carries readings"] --> D["Link repaired<br>and stable"] --> E["Back to the<br>main path"]
```

## Modules

Each module has a page with its theory, a flowchart, the numbers it uses and something to try.
Start at **[docs/modules](docs/modules/README.md)**.

| | Module | In one sentence |
| --- | --- | --- |
| 1 | [Network](docs/modules/01-network.md) | Builds the simulated network and removes it safely |
| 2 | [Sensors](docs/modules/02-sensors.md) | Send readings and can play 12 scenarios, from normal to broken |
| 3 | [HEAD](docs/modules/03-head.md) | Checks and judges every reading |
| 4 | [Hazard zones](docs/modules/04-hazard-zones.md) | Combine sensors, so that one broken probe raises no full alarm |
| 5 | [Adaptive sampling](docs/modules/05-adaptive-sampling.md) | Lets sensors in trouble report up to 50 times faster |
| 6 | [Forwarding](docs/modules/06-forwarding.md) | Finds paths, avoids loops and sets priorities |
| 7 | [Adaptive polling](docs/modules/07-adaptive-polling.md) | Asks the switches more often when it matters |
| 8 | [Backup path](docs/modules/08-backup-path.md) | Moves readings away from a full or broken link |
| 9 | [Prediction](docs/modules/09-prediction.md) | Estimates what may become critical next |
| 10 | [Topology Extender](docs/modules/10-topology-extender.md) | Adds switches and sensors to the running network |
| 11 | [Dashboard](docs/modules/11-dashboard.md) | Shows all of it without disturbing anything |

## Setup

You need Linux with root access; it was developed on Ubuntu 22.04. A virtual machine is a good
choice, because Mininet changes the network configuration of the computer it runs on.

```bash
sudo apt install mininet openvswitch-switch python3-venv
git clone https://github.com/sumithreddy11/net-pulse.git
cd net-pulse

# HEAD, sensors, predictions and dashboard: Python 3.10 or newer
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt

# Controller: Ryu 4.34 needs Python 3.9 and an old setuptools
python3.9 -m venv ~/ryu-env
~/ryu-env/bin/pip install "setuptools<58" wheel
~/ryu-env/bin/pip install --no-build-isolation -r requirements-controller.txt
```

Ubuntu 22.04 does not include Python 3.9. It is available from the
[deadsnakes archive](https://launchpad.net/~deadsnakes/+archive/ubuntu/ppa). If the controller
environment is somewhere other than `~/ryu-env`, set `RYU_MANAGER` to its `ryu-manager`.

## Run

```bash
source .venv/bin/activate

python3 -m netpulse net10 network     # terminal 1: controller and network, stays open
python3 -m netpulse net10 start       # terminal 2: everything else
```

Then open <http://127.0.0.1:15000>. `net50` and `net100` start the bigger networks; wait until
terminal 1 says `RUNNING`. Run one network at a time.

Some things to try:

```bash
python3 -m netpulse net10 scenario SENSOR-006 critical    # a dangerous reading
python3 -m netpulse net10 scenario SENSOR-001 stuck       # a broken probe
python3 -m netpulse net10 scenario SENSOR-006 normal      # and back
python3 -m netpulse net10 status
python3 -m netpulse net10 stop
```

In the Mininet terminal of `net10`, `link cs3 cs5 down` cuts the main link and the backup path takes
over. `link cs3 cs5 up` repairs it, and `exit` removes the network after `stop`.

Every run prints its seed. Set `SDN_SEED` to that number to repeat the same readings, and
`SDN_FAULT_FRACTION=0.2` to give a random fifth of the sensors a fault.

## Tests

```bash
./run_tests.sh             # everything that needs no network
./run_tests.sh zones       # only the modules with "zones" in their name
```

The controller tests use Ryu's real OpenFlow messages with simulated switches. With a network
running, `python3 tests/browser/check_dashboard.py` opens every dashboard page in Firefox.

## Project layout

```
netpulse/
  launcher.py     the commands shown above
  controller/     Ryu application: forwarding, polling, backup path
  head/           receives and judges readings, correlates zones
  sensors/        simulated sensors and their scenarios
  prediction/     escalation and time-to-critical models
  extender/       adds switches and sensors to a running network
  network/        Mininet topologies, queues, start and stop
  dashboard/      Flask API and web pages
  core/           what several programs share
config/           one folder per network, and the sensor catalog
docs/             architecture, and one page per module
tests/            unit, controller and browser tests
```

Settings are in `config/<network>/`. Databases, logs and status files go to `runtime/<network>/` and
can be deleted when nothing is running.

## Limits

- All readings are simulated, and everything runs on one computer.
- The dashboard has no login and only listens on `127.0.0.1`. The Topology Extender runs commands as
  root, so do not make the dashboard reachable from other machines.
- Sensor messages are identified by address and are not encrypted or signed.

## Licence

[MIT](LICENSE). The 3D view uses [three.js](https://threejs.org) r128 (MIT licence), included in
`netpulse/dashboard/static/js/three.min.js`.
