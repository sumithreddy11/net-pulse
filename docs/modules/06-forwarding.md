# 6. Forwarding

**Purpose:** bring every packet to its destination, with the right priority, over links that work.

## Theory

An OpenFlow switch has a table of rules. If a packet matches one, the switch forwards it on its own and
at full speed. If not, it asks the controller. The controller works out the way, installs a rule and
sends the packet on. So only the first packet of a connection is slow. This is called **reactive
forwarding**.

Two problems need care:

- **Loops.** A packet to an unknown address has to be sent everywhere (flooding), and it would circle in
  a loop. The controller computes a **spanning tree**, a selection of links without a loop, and floods
  only along it. Known traffic uses all links.
- **Overload.** After a failure many packets have no rule at the same time. If the controller handles
  them all, it misses its own link checks and declares healthy links dead, which causes even more
  packets without a rule. A guard breaks this circle.

## Flow: a packet without a rule

```mermaid
flowchart TD
    A(["Packet-in from a switch"]) --> B{"Same flow handled<br>within the last second?"}
    B -- yes --> B2["Forward it the same way"]
    B -- no --> C["Learn the sender's place,<br>recognise the sensor"]
    C --> D{"Is the destination's<br>place known?"}
    D -- no --> E{"Have the links been<br>stable for 3 s?"}
    E -- no --> E2["Hold back, the host asks again"]
    E -- yes --> E3["Flood along the spanning tree"]
    D -- yes --> F["Find the shortest working path"]
    F --> G["Choose queue and priority<br>from the sensor's class"]
    G --> H["Install the rule and forward the packet"]
    H --> I(["The switch handles the rest alone"])
```

The shortest path is found with a **breadth-first search**: first all neighbours, then their
neighbours, until the destination is reached. The first path found has the fewest switches.

## Priority and queue

| Sensor class | Queue | Normal rule priority | In trouble |
| --- | --- | --- | --- |
| Safety | 0 critical | 107 | 207 |
| Control | 0 critical | 106 | 206 |
| Condition | 1 high | 105 | 205 |
| Process | 2 standard | 103 | 203 |
| Routine | 3 routine | 101 | 201 |

The two columns do different things. The **queue** decides who gets bandwidth when a link is full. The
**rule priority** decides which rule wins when several match the same packet.

A sensor is "in trouble" if its [zone](04-hazard-zones.md) asks for priority, or if it sends at least
five times its usual amount and at least 100 kbit/s. It returns to normal after three calm
measurements in a row.

## Flow: a link fails

```mermaid
flowchart TD
    A(["Switch reports a port down"]) --> B["Mark the port as unusable"]
    B --> C["Forget hosts learned behind it"]
    C --> D["Compute a new spanning tree"]
    D --> E["Delete only rules that use this port"]
    E --> F["The next packet asks the controller"]
    F --> G["New rule over another path"]
    A --> H["Backup path activates at once<br>if it is the main link"]
```

## Good to know

- Address requests and sensor readings always reach the controller. Other traffic without a rule is
  limited to 100 packets per second and switch.
- Rules that nobody uses for 120 seconds disappear.
- In the larger networks a sensor is only accepted from the hardware address that belongs to its host.
- Finding links uses LLDP: the controller sends a small packet out of every port and sees where it
  arrives.

## Files

| File | Task |
| --- | --- |
| `controller/forwarding.py` | packets without a rule, rules and priorities |
| `controller/topology_events.py` | links and ports, spanning tree, shortest path |
| `controller/packet_in_guard.py` | protection against overload |
| `controller/sensor_identity.py` | which sensor is behind an address |

Previous: [Adaptive sampling](05-adaptive-sampling.md) · [All modules](README.md) · Next: [Adaptive polling](07-adaptive-polling.md)
