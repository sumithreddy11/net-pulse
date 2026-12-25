# NET PULSE

A software-defined network that watches its own sensors. NET PULSE simulates an industrial site with
10, 50 or 100 sensors in [Mininet](https://mininet.org), steers their traffic with an OpenFlow
controller, and shows what is happening on a live dashboard.

When readings look dangerous, the network reacts: it looks at that zone more often, gives its packets
priority and samples the affected sensors faster. When a link fails or is overloaded, sensor traffic
moves to a backup path.

![Dashboard overview](docs/images/overview.png)

## What it does

- **Judges every reading.** The HEAD service checks who sent it, applies the limits and recognises
  sensors that are stuck, jumping or flapping.
- **Tells a hazard from a broken probe.** Sensors are grouped into hazard zones. A zone only becomes
  critical when several of its sensors agree.
- **Closes the loop.** A zone in trouble makes the controller poll faster and raise the priority of
  its sensors. Such a command expires by itself, so the network returns to normal if the HEAD stops.
- **Keeps sensor data moving.** Four queues separate critical from routine traffic, and a backup path
  takes over on congestion or link failure.
- **Predicts.** Two small models estimate whether a sensor will become critical, and when. This is
  advice only: a prediction never raises or hides an alarm.
- **Grows while running.** The Topology Extender adds switches and sensors to the live 10-sensor
  network and places them where traffic is lowest.

| Hazard zones | Topology |
| --- | --- |
| ![Hazard zones](docs/images/zones.png) | ![Topology in 3D](docs/images/topology.png) |

## How it fits together

```mermaid
flowchart LR
    S["Sensors<br>(Mininet hosts)"] -- "UDP readings" --> SW["Open vSwitch"]
    SW --> H["HEAD"]
    C["Ryu controller"] -- "rules, queues,<br>backup path" --> SW
    SW -- "counters, events" --> C
    H -- "polling and priority<br>commands" --> C
    H -- "sampling rate" --> S
    H --> P["Prediction worker"]
    P --> H
    C --> D["Dashboard"]
    H --> D
    P --> D
```

[docs/architecture.md](docs/architecture.md) explains the parts and the decisions behind them.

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

## Layout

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
tests/            unit, controller and browser tests
```

Settings are in `config/<network>/`. Databases, logs and status files go to `runtime/<network>/` and
can be deleted when nothing is running.

## Limits

- All readings are simulated, and everything runs on one computer. Nothing here has been tested with
  real sensors or switches, and it is not a safety system.
- The prediction models are trained on synthetic data. Their percentages are not calibrated.
- The dashboard has no login and only listens on `127.0.0.1`. The Topology Extender runs commands as
  root, so do not make the dashboard reachable from other machines.
- Sensor messages are identified by address and are not encrypted or signed.

## Licence

[MIT](LICENSE). The 3D view uses [three.js](https://threejs.org) r128 (MIT licence), included in
`netpulse/dashboard/static/js/three.min.js`.
