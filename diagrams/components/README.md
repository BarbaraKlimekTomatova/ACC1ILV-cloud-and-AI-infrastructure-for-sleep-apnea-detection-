# Component diagram

Source (PlantUML): [AB_component-services.puml](AB_component-services.puml) · Image: [AB_component-services.png](AB_component-services.png)

UML component notation with **ball-and-socket**: a ball (lollipop) on a component = an interface it
**provides**, a half circle (socket) = an interface it **requires**; a socket around a ball = the two are
connected (assembly). For a Kafka topic the producer provides the topic and the consumers require it;
Kafka itself (Strimzi) only carries the messages and is shown in the deployment view.
How the data flows through these interfaces is shown in the [architecture overview](../overview/README.md),
the order of the messages in the [sequence diagrams](../sequences/README.md).

The view is split into three diagrams, so each one stays readable:

| Diagram | Shows |
| --- | --- |
| [AB_component-services](AB_component-services.puml) · [png](AB_component-services.png) | all services and their Kafka topics, the LLM (`/api/generate`), the Kubernetes API and the dashboard |
| [AB_component-database](AB_component-database.puml) · [png](AB_component-database.png) | PostgreSQL provides `SQL`; every service requires it and writes only its own table ([ADR 0007](../../ADR/0007-one-postgresql-database-with-table-ownership.md)) |
| [AB_component-monitoring](AB_component-monitoring.puml) · [png](AB_component-monitoring.png) | six services and the Kafka exporter provide `/metrics`, Prometheus requires it and provides the PromQL API, Grafana requires that ([ADR 0006](../../ADR/0006-monitoring-system-and-ai-behaviour.md)) |

The **logical view** of the 4+1 model (and the Containers / Components level of C4): all services, the
interfaces between them and who owns what.

| Interface | Kind | Sends / writes / offers | Reads / calls |
| --- | --- | --- | --- |
| `raw-signals` | Kafka topic | device-simulator | apnea-detector (groups `apnea-detector`, `apnea-raw-store`), alert-check |
| `apnea-events` | Kafka topic | apnea-detector | ahi-triage |
| `alerts` | Kafka topic | alert-check | alert-service |
| `carbon-signal` | Kafka topic | carbon-scheduler | apnea-detector, model-trainer (`carbon_wait.py`) |
| `SQL`, one writer per table ([ADR 0007](../../ADR/0007-one-postgresql-database-with-table-ownership.md)) | PostgreSQL | PostgreSQL | apnea-detector, ahi-triage, model-trainer, alert-service, doctor-dashboard, carbon-scheduler (each writes only its own table, all can read) |
| Kubernetes API (patch HPA and Deployment, create Job) | HTTPS | Kubernetes | carbon-scheduler (UC5) |
| dashboard | HTTP | doctor-dashboard | the doctor's browser (UC4) |
| `/api/generate` | HTTP | Ollama (local LLM, [ADR 0009](../../ADR/0009-llm-summary-with-a-local-model.md)) | ahi-triage |
| `/metrics` (ports 8000–8005, 9308) | HTTP | apnea-detector, ahi-triage, alert-check, alert-service, carbon-scheduler, device-simulator, Kafka exporter (consumer lag) | Prometheus → Grafana |
| `services/common` (`features.py`, `fast_model.py`) | Python library | – | apnea-detector, model-trainer ([ADR 0008](../../ADR/0008-one-feature-code-for-training-and-live.md)) |
| `model_versions.artifact` | PostgreSQL | model-trainer (F1 gate sets `approved`) | apnea-detector (newest approved model, ADR 0013) |

The JSON Schema of every topic is in [`kafka/schemas/`](../../kafka/schemas/). The alert path
(`raw-signals` → alert-check → `alerts` → alert-service) never waits for low carbon
([ADR 0002](../../ADR/0002-separate-alert-path-that-never-waits.md)).

![AB_component-services](AB_component-services.png)

![AB_component-database](AB_component-database.png)

![AB_component-monitoring](AB_component-monitoring.png)
