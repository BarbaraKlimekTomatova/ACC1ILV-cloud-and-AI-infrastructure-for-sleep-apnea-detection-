# UC5 – Adapt to carbon intensity

Use cases overview: [README](../../README.md#use-cases) · All sequence diagrams: [README](README.md) · Source (PlantUML): [A_UC5-adapt-to-carbon.puml](A_UC5-adapt-to-carbon.puml) · Image: [A_UC5-adapt-to-carbon.png](A_UC5-adapt-to-carbon.png)

| | |
| --- | --- |
| **Actor** | Carbon intensity source (simulated daily curve or CSV, regions AT / NO / PL) |
| **Goal** | When the carbon intensity changes, the system changes its behaviour automatically: it delays the analysis or uses the fast model, lowers the maximum number of detector pods, moves the detector to a cleaner region and starts the weekly training only in a low-carbon window. |
| **Trigger** | Every `STEP_S` seconds of the (simulated) clock. |
| **Precondition** | The carbon-scheduler runs in Kubernetes with a ServiceAccount that may patch the HPA and the Deployment `apnea-detector` and create Jobs; the nodes have a `region` label. |
| **Services** | `carbon-scheduler`, Kubernetes API, `apnea-detector`, `model-trainer` (UC7) |
| **Data** | Kafka `carbon-signal`; table `carbon_decisions` (owner Aliénor); reads `model_versions.trained_at` |
| **Decisions** | [ADR 0003](../../ADR/0003-carbon-aware-strategy.md), [ADR 0004](../../ADR/0004-carbon-aware-redeployment.md), [ADR 0005](../../ADR/0005-model-lifecycle-carbon-aware-retraining.md), [ADR 0007](../../ADR/0007-one-postgresql-database-with-table-ownership.md) |

## Main flow (step numbers of the diagram)
1. **1–2:** the carbon-scheduler reads the carbon intensity (gCO₂/kWh) of AT, NO and PL.
2. **3:** region: it stays, unless another region is cleaner by more than 20 % and the last move was at least 15 minutes ago (no moving back and forth, ADR 0004).
3. **4:** mode: `high_carbon` if the intensity of the region is above 300 gCO₂/kWh, else `low_carbon`.
4. **5–7:** if the region is not the one the detector runs in, it patches the node affinity of the Deployment `apnea-detector` to the new region. Kubernetes does a rolling update: the new pod starts on a node of that region, then the old pod stops (ADR 0004).
5. **8–10:** if the maximum number of detector pods does not fit the mode, it patches the HPA of the apnea-detector: `maxReplicas = 1` in `high_carbon`, `3` in `low_carbon` (ADR 0003).
6. **11–12:** every decision is logged in `carbon_decisions` (`move`, `pause`, `resume`, `scale`, with the reason).
7. **13–15:** when the region or the mode changed (or the intensity moved by more than 10 %), it sends `carbon-signal`. The apnea-detector decides: accurate model, fast model or pause (UC2).
8. **16–19:** in `low_carbon` it checks when the model was trained last. If it is more than 7 days ago, it creates a Job from the CronJob `model-trainer` (`triggered_by = schedule`), so training runs only in a low-carbon window (continues in UC7, ADR 0005).

The Kubernetes steps (5–10, 18–19) run when the carbon-scheduler runs in the cluster (`K8S_ACTUATE=1`, ServiceAccount and Role in `k8s/carbon-scheduler.yaml`).

## Alternative flows
- **A1 – nothing changed:** no patch, no row, no message.
- **A2 – the Kubernetes API does not answer:** the error is logged and the patch is tried again at the next step; `carbon-signal` is still sent, so the detector still changes its model.
- **A3 – demo:** `FORCE_MODE=high_carbon` or `REGIONS=AT,PL` show the `high_carbon` behaviour at any time.

## Postcondition
The detector runs in the cleanest region with the right model and number of pods, the training runs only when the electricity is clean, and every decision is in `carbon_decisions`.

## Sequence diagram

![A_UC5-adapt-to-carbon](A_UC5-adapt-to-carbon.png)
