# 9. Prediction

**Purpose:** give an early hint which sensors may become critical, and how soon.

## Theory

Both models use **gradient boosting**: 50 small decision trees, each of which corrects the remaining
errors of those before it. The method suits small tables of numbers, trains within seconds and needs no
graphics card.

- The **classifier** estimates whether a sensor will be critical within the next 10 seconds.
- The **regressor** estimates how many seconds remain, up to 40.

A model always gives an answer, even for a situation it has never seen. So each one remembers the range
of its training data and marks everything outside it as unfamiliar.

## Flow

```mermaid
flowchart TD
    subgraph T["Once, when the worker starts"]
        A["Simulate 120 sensor histories:<br>noise, peaks, real escalations"] --> B["Same history analysis<br>as for live readings"]
        B --> C["Train both models on 70 % of the histories"]
    end
    C --> D
    subgraph L["Every second"]
        D["Read the state of all sensors"] --> E{"Already critical,<br>or sensor broken?"}
        E -- yes --> F["Not applicable, with the reason"]
        E -- no --> G["Five features"]
        G --> H["Probability and time to critical"]
        H --> I{"Within the<br>training range?"}
        I -- no --> J["Mark as unfamiliar"]
        I -- yes --> K["Publish"]
        J --> K
    end
```

## The five features

| Feature | Why it helps |
| --- | --- |
| duration of the problem | lasting problems are more serious |
| repetitions | a returning problem is rarely a coincidence |
| slope | how fast the value moves |
| risk score | the HEAD's own summary |
| distance from the normal value | how far it has come already |

The distance is divided by a typical spread for each sensor. That way 5 °C and 5 ppm mean the same to
the model.

## What it may and may not do

| | |
| --- | --- |
| May | appear on the dashboard, influence the order of sensors there, keep a sensor from being [sampled faster](05-adaptive-sampling.md) if it is unsure |
| May not | raise, hide or change an alarm, or change the level of a zone |

This separation is deliberate. The models learn from simulated data, and their percentages have not been
calibrated: 70 % does not mean that it happens in 7 of 10 cases. Safety decisions stay with rules that
can be checked.

The worker is a separate program. If it stops, its predictions count as outdated after 5 seconds and
everything else continues.

## Try it

```bash
python3 -m netpulse.prediction.models
```

This measures both models on 60 new simulated histories that were not used for training.

## Files

| File | Task |
| --- | --- |
| `prediction/training_data.py` | simulated histories |
| `prediction/models.py` | both models and their test |
| `prediction/prediction_worker.py` | scores all sensors once a second |
| `core/prediction_reader.py` | how other programs read the result |

Previous: [Backup path](08-backup-path.md) · [All modules](README.md) · Next: [Topology Extender](10-topology-extender.md)
