# Architecture overview (not UML)

Source (PlantUML): [B_data-flow.puml](B_data-flow.puml) · Image: [B_data-flow.png](B_data-flow.png)

A plain box-and-arrow picture of **where the data goes**. It is on purpose **not a UML diagram**:
every box is just a box (a service, a Kafka topic, a table or something outside our services), coloured by kind,
and there are no UML elements such as components, interfaces, forks or decisions.
The UML views are the [component diagram](../components/README.md) (interfaces) and the
[sequence diagrams](../sequences/README.md) (order of the messages).

The picture has three separate flows, so the layers are not mixed:

1. **Data flow of one night (UC1–UC4):** `device-simulator` → **raw-signals** → `apnea-detector` → **apnea-events** →
   `ahi-triage` → table `results` (with the LLM summary from Ollama). The same minutes also go to
   `alert-check` → **alerts** → `alert-service` → table `alerts`, which never waits for low carbon
   ([ADR 0002](../../ADR/0002-separate-alert-path-that-never-waits.md)). The `doctor-dashboard` reads the tables and writes `decisions`.
2. **Carbon control (UC5):** `carbon-scheduler` reads the carbon intensity, sends **carbon-signal** (the detector picks
   accurate / fast / pause, [ADR 0003](../../ADR/0003-carbon-aware-strategy.md)), patches Kubernetes (max pods, region,
   [ADR 0004](../../ADR/0004-carbon-aware-redeployment.md)), starts the training and logs every decision in `carbon_decisions`.
3. **Model lifecycle (UC7):** the `model-trainer` Job trains, runs the F1 gate and writes `model_versions`;
   the detector takes the newest approved model from there ([ADR 0013](../../ADR/0013-model-file-inside-the-detector-image.md)) ([ADR 0005](../../ADR/0005-model-lifecycle-carbon-aware-retraining.md)).

Solid arrows are data (Kafka message, SQL, HTTP), dashed arrows are control (carbon mode, Kubernetes patch, start of a Job, new model).
Every table is written only by its owner ([ADR 0007](../../ADR/0007-one-postgresql-database-with-table-ownership.md)).

![B_data-flow](B_data-flow.png)
