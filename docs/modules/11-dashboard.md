# 11. Dashboard

**Purpose:** show people what the network sees, decides and does.

## Theory

A monitoring page must never disturb what it monitors. The dashboard therefore opens the databases
**read-only** and reads the status files of the other programs. If it crashes, the network does not
notice. The only pages that change anything are part of the Topology Extender.

Old information that looks current is worse than none. So every status has a time, and a page shows
outdated values as stale or offline.

## Flow: one refresh

```mermaid
flowchart LR
    subgraph R["Written by the other programs"]
        T[("telemetry.db<br>controller")]
        H[("traffic_head.db<br>HEAD")]
        D[("decisions.db<br>reasons")]
        J["Status files<br>(JSON)"]
    end
    R -- "read-only" --> F["Flask API"]
    F --> G{"Is it recent?"}
    G -- yes --> V["Current value"]
    G -- no --> S["Stale or offline"]
    V --> B["Page in the browser"]
    S --> B
    B -- "asks again regularly" --> F
```

## Pages

| Page | Shows |
| --- | --- |
| Overview | state of the whole network at a glance |
| Topology | the network in 3D, with load and backup path |
| Traffic | load of the switch ports |
| Flow rules | rules and traffic of each sensor |
| Switches and ports | every switch and its ports |
| Adaptive polling | interval, load, backup path |
| Hazard zones | levels, evidence and all decisions with reasons |
| Incidents | what is wrong now and what changed |
| Sensors | one sensor in detail: value, limits, diagnosis, prediction |
| Controller | load of the controller |
| Logs | all messages in one place, with export |
| Topology Extender | preview and apply |

## From a fault to advice

```mermaid
flowchart LR
    A["Abnormal reading"] --> B["Cause stored by the HEAD"]
    B --> C{"Known problem of<br>this sensor type?"}
    C -- yes --> D["Advice from the sensor catalog"]
    C -- no --> E["General explanation of the cause"]
```

If no entry fits, the page says so. No advice is better than wrong advice.

## Files

| File | Task |
| --- | --- |
| `dashboard/app.py` | starts the web server on `127.0.0.1:15000` |
| `dashboard/live.py` | read-only access to databases and status files |
| `dashboard/network_api.py`, `control_api.py`, `sensors_api.py`, `extender_api.py` | data for the pages |
| `dashboard/incidents.py`, `diagnosis.py`, `logs.py` | incidents, advice and logs |
| `dashboard/layout.py`, `static/js/view3d.js` | the 3D view |
| `dashboard/static/js/pages/` | one small file per page |

Previous: [Topology Extender](10-topology-extender.md) · [All modules](README.md)
