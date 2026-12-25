# 10. Topology Extender

**Purpose:** add switches and sensors to the running 10-sensor network from the dashboard.

## Theory

Where should a new sensor go? Taking the switches in turn (**round robin**) ignores that sensors send
different amounts. The extender uses a **greedy** method: every new sensor goes to the switch with the
least traffic so far. This is simple, fast and usually close to the best distribution. The preview shows
the difference to round robin.

Changing a running system is risky, so planning and doing are separate. The preview changes nothing and
shows every command that would run.

## Flow

```mermaid
flowchart TD
    A(["Choose switches and sensors"]) --> B["Preview"]
    B --> C["Place each sensor at the<br>switch with the least traffic"]
    C --> D["Give out addresses, names and zones"]
    D --> E["Show the plan and all commands"]
    E --> F{"Apply?"}
    F -- no --> A
    F -- yes --> G["1. Connect switches and hosts"]
    G --> H["2. Write the extended configuration"]
    H --> I["3. Set up queues on the new ports"]
    I --> J["4. Restart the HEAD"]
    J --> K["5. Start the new sensors"]
    K --> L(["Report of all five steps"])
    G -. "a step fails" .-> M["Stop and show how far it got"]
    H -.-> M
    I -.-> M
    J -.-> M
    K -.-> M
```

## Step by step

1. New switches continue the chain at the last one, for example s5 to s6.
2. Mininet cannot add nodes from outside. The extender uses the same Linux building blocks as Mininet:
   switches, patch ports, network namespaces and virtual cables.
3. New sensors of one type form a zone of their own if there are at least two and nobody has placed that
   type in a zone yet. Half of them must agree for `CRITICAL`.
4. The controller notices the changed configuration by itself. Only the HEAD is restarted, and its
   database remains.
5. `stop` removes everything that was added. The files in `config/` never change.

## Good to know

- It works with `net10` only.
- Twelve sensor types are available, described in `config/sensor_catalog.json`.
- The commands run as root. That is one reason why the dashboard can only be reached from the same
  computer.

## Files

| File | Task |
| --- | --- |
| `extender/planner.py` | placement, addresses and zones |
| `extender/attach.py` | commands for the running network |
| `extender/pipeline.py` | the five steps, and removal |
| `extender/descriptor.py`, `catalog.py` | network description and sensor types |

Previous: [Prediction](09-prediction.md) · [All modules](README.md) · Next: [Dashboard](11-dashboard.md)
