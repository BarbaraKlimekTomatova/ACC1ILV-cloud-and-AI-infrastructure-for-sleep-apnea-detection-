# Home Sleep Apnea Screening – a carbon-aware AI system on Kubernetes

Course project for **ACC1ILV – Cloud and AI Infrastructure**
Team: Barbara Klimek Tomatova, Aliénor Franck de Préaumont

Decisions: [ADR/](ADR/README.md) · How to run: [RUN.md](RUN.md)

## Key idea: carbon-aware screening

The night analysis is **not urgent**: the result only has to be ready for the doctor by **08:00** in the morning. So the system does not have to run it as soon as the data arrives. It can **wait for electricity with lower CO₂** (the nights wait safely in Kafka), and it can **switch between a fast and an accurate model** depending on the carbon intensity and the time left until 08:00.

**Urgent alerts are the exception:** when the oxygen level (SpO₂) drops below 80 %, the alert **always runs immediately** and reaches the doctor within 5 seconds, in every carbon mode. See [ADR 0002](ADR/0002-separate-alert-path-that-never-waits.md) and [ADR 0003](ADR/0003-carbon-aware-strategy.md).

---

## Contents

1. [Technical implementation](#1-technical-implementation)
2. [Data handling](#2-data-handling)
3. [Architecture and documentation](#3-architecture-and-documentation)
4. [Sustainability and deployment](#4-sustainability-and-deployment)
5. [Operations, observability and CI/CD](#5-operations-observability-and-cicd)
6. [About the project and use cases](#6-about-the-project-and-use-cases)
7. [Work split](#7-work-split)

---

## 1. Technical implementation

### 1.1 Code: 8 services and tests

The system has **8 services**, each in its own folder with its own Dockerfile, so each one runs as its own container in Kubernetes. They talk only through Kafka topics and the PostgreSQL tables (the full table is in [3.1](#31-system-architecture)).

We test the code on three levels:

- **Unit tests:** 187 tests in 18 files with pytest, one folder per service in [tests/](tests/). They run without Docker: `pytest` (see [RUN.md](RUN.md), section 4).
- **Whole flow in Kubernetes:** [k8s/e2e.sh](k8s/e2e.sh) sends the 5 demo nights through all services on kind and checks that every night has a result.
- **Whole flow in docker compose:** [scripts/compose-e2e.sh](scripts/compose-e2e.sh) does the same without Kubernetes.
- **One night step by step:** [notebooks/pipeline_walkthrough.ipynb](notebooks/pipeline_walkthrough.ipynb) runs one real night through the service code without Kafka or Docker.
 

### 1.2 AI model integration

- **Apnea detector (accurate model):** a scikit-learn `HistGradientBoostingClassifier` decides for every minute of the night whether it is an apnea minute. It uses SpO₂, airflow and breathing movement features ([services/common/features.py](services/common/features.py), the same code for training and live, [ADR 0008](ADR/0008-one-feature-code-for-training-and-live.md)).
- **Fast model:** a simple rule on the SpO₂ drop. It costs almost no CPU, so the detector uses it when the carbon intensity is high and 08:00 is close ([ADR 0003](ADR/0003-carbon-aware-strategy.md)).
- **Training with an F1 gate:** [services/model-trainer/train.py](services/model-trainer/train.py) trains a new version only in a low-carbon window, tests it on the held-out Apnea-ECG nights, and the new version is used only if its F1 is above our threshold ([ADR 0005](ADR/0005-model-lifecycle-carbon-aware-retraining.md)).
- **LLM summary:** a small local LLM (Ollama, `llama3.2:1b`) writes two sentences for the doctor. It runs inside our system, so no patient data leaves it ([ADR 0009](ADR/0009-llm-summary-with-a-local-model.md)).
- **Limits of the model:** what the AHI from our model means compared to the clinical AHI: [doc/model-limits.md](doc/model-limits.md).

![Grafana: model confidence](doc/img/grafana-model.png)

---

## 2. Data handling

**Data source.** Real open nights from PhysioNet: UCDDB (25 nights, 20 for training and 5 for the live demo) and Apnea-ECG (8 nights, held-out test). We keep only what a home device measures: SpO₂, airflow, chest and belly movement ([data/DATA.md](data/DATA.md), [ADR 0011](ADR/0011-open-physionet-data.md)).

**Pipeline.** Three scripts, each reads the folder of the step before:
`01_download.py` → `data/raw/` → `02_clean.py` → `data/clean/` → `03_to_kafka_messages.py` → `kafka/messages/`.

**Messages.** 4 Kafka topics (`raw-signals`, `apnea-events`, `alerts`, `carbon-signal`). Every message is checked against a JSON Schema in [kafka/schemas/](kafka/schemas/). Kafka is also our buffer: nights wait there while the carbon intensity is high ([ADR 0001](ADR/0001-kafka-as-a-buffer-for-time-shifting.md)). Every consumer can get a message twice without harm ([ADR 0012](ADR/0012-at-least-once-delivery-idempotent-consumers.md)).

**Storage.** One PostgreSQL database with 7 tables, each table is written by only one service ([ADR 0007](ADR/0007-one-postgresql-database-with-table-ownership.md), [doc/database-tables.md](doc/database-tables.md), ER diagram in [diagrams/db_schema/](diagrams/db_schema/README.md)).

**Privacy and retention.** Pseudonymised patient IDs, the LLM gets only numbers, and old raw signals are deleted by [db/maintenance/retention.sql](db/maintenance/retention.sql) ([doc/data-privacy.md](doc/data-privacy.md)).

![Kafka topics](doc/img/kafka-topics.png)

---

## 3. Architecture and documentation

### 3.1 System architecture

**Services**

| Microservice | Use cases | What it does | Its data | Owner |
| --- | --- | --- | --- | --- |
| `device-simulator` | UC1 | Simulates the home device: replays the 5 demo nights (SpO₂ and breathing), one `raw-signals` message per minute. A burst mode sends many nights at once (to test scaling). | – (PhysioNet nights, `kafka/messages/`) | Aliénor |
| `apnea-detector` | UC2, UC5 | Saves the raw night, finds apnea events with the fast or the accurate model (chosen by the carbon mode) and estimates the CO₂ of each night. Pauses while the carbon intensity is high. Scales from 1 to 3 pods. Takes the newest approved model from `model_versions` (ADR 0013); sends no alerts (only alert-check does). | PostgreSQL: `raw_nights` | Barbara |
| `alert-check` | UC3 | Own small service (`services/alert-check/`): reads the same raw data with its own consumer group `alert-check` that is never paused. If SpO₂ < 80 %, it sends a message to the `alerts` topic. It is the only service that sends to `alerts` (one alert path, ADR 0002). | – | Aliénor |
| `ahi-triage` | UC2 | Counts the events of a night, calculates the AHI and severity and saves the result in `results` (the doctor-dashboard reads it there). | PostgreSQL: `results` | Barbara |
| `alert-service` | UC3 | Reads the `alerts` topic and stores the alerts in the `alerts` table right away (at most one per night in 10 minutes, so a long drop is one alert), so the dashboard can show it to the doctor. Measures the alert latency (< 5 s). | PostgreSQL: `alerts` | Aliénor |
| `doctor-dashboard` | UC3, UC4 | Patients sorted by severity, SpO₂ chart, AHI trend over several nights and alerts. The doctor approves or corrects each result; every decision is logged. | PostgreSQL: `decisions` (audit log) | Barbara |
| `carbon-scheduler` | UC5 | Simulates the carbon intensity of three regions (AT / NO / PL, daily curve or CSV), picks the cleanest region (only if > 20 % cleaner, at most every 15 min) and sends the carbon mode to the `carbon-signal` topic. In Kubernetes it moves the detector pod to that region (node affinity), sets the max number of detector pods (3 / 1 in high carbon) and, in low carbon, starts the weekly training Job (ADR 0005). Logs every pause / resume / move / scale. | PostgreSQL: `carbon_decisions` | Aliénor |
| `model-trainer` (Kubernetes Job) | UC7 | Trains a new version of the AI model only in a low-carbon window, measures F1 and CO₂. The new version is used only if F1 is above our threshold. | PostgreSQL: `model_versions` | Barbara |

**Other components**

| Component | Why we need it |
| --- | --- |
| **Kafka** | A buffer for time-shifting: nights wait safely until the electricity is cleaner, and alerts use their own consumer group so they never wait. Topics: `raw-signals`, `apnea-events`, `alerts`, `carbon-signal` (the result of a night is not a topic: it is in the table `results`, one topic less to run). See [ADR 0001](ADR/0001-kafka-as-a-buffer-for-time-shifting.md). |
| **PostgreSQL** | One database with 7 tables; each table is written by only one service ([ADR 0007](ADR/0007-one-postgresql-database-with-table-ownership.md), [doc/database-tables.md](doc/database-tables.md)). |
| **Kubernetes** | kind locally and on one Google Cloud VM ([ADR 0015](ADR/0015-gcp-deployment-on-one-vm-with-kind.md)). Nodes labelled AT / NO / PL (simulated regions), HPA for the detector. |
| **Prometheus + Grafana** | System health (latency, Kafka lag, pods) and AI behaviour (model, confidence, drift, CO₂). |
| **GitHub Actions** | Tests, builds and deploys the services; checks the F1 score of a new model before it is used. |

Compared to checkpoint 1 we removed **ZeroMQ** (alerts now go through Kafka) and **etcd** (the carbon mode is a Kafka topic), so every technology we keep has a clear reason.

**Technology choices** (small choices, not architectural decisions): kind for local Kubernetes, JSON Schema for messages, scikit-learn for the model, CodeCarbon for the CO₂ of training, Streamlit for the doctor dashboard.

### 3.2 Architecture decision records

We wrote **15 ADRs**, each with the options we compared, the trade-offs and the sustainability effect. The list with one sentence per decision is in [ADR/README.md](ADR/README.md).

| ADR | Decision |
| --- | --- |
| [0001](ADR/0001-kafka-as-a-buffer-for-time-shifting.md) | Kafka as a buffer for time-shifting |
| [0002](ADR/0002-separate-alert-path-that-never-waits.md) | Separate alert path that never waits |
| [0003](ADR/0003-carbon-aware-strategy.md) | Carbon-aware strategy |
| [0004](ADR/0004-carbon-aware-redeployment.md) | Carbon-aware redeployment |
| [0005](ADR/0005-model-lifecycle-carbon-aware-retraining.md) | Model lifecycle, carbon-aware retraining |
| [0006](ADR/0006-monitoring-system-and-ai-behaviour.md) | Monitoring of the system and the AI behaviour |
| [0007](ADR/0007-one-postgresql-database-with-table-ownership.md) | One PostgreSQL database with table ownership |
| [0008](ADR/0008-one-feature-code-for-training-and-live.md) | One feature code for training and live |
| [0009](ADR/0009-llm-summary-with-a-local-model.md) | LLM summary with a local model |
| [0010](ADR/0010-how-we-measure-co2.md) | How we measure CO₂ |
| [0011](ADR/0011-open-physionet-data.md) | Open PhysioNet data |
| [0012](ADR/0012-at-least-once-delivery-idempotent-consumers.md) | At-least-once delivery, idempotent consumers |
| [0013](ADR/0013-model-file-inside-the-detector-image.md) | Model file inside the detector image |
| [0014](ADR/0014-container-registry-and-cd.md) | Container registry and CD |
| [0015](ADR/0015-gcp-deployment-on-one-vm-with-kind.md) | Google Cloud deployment on one VM with kind |

### 3.3 UML diagrams

All diagrams are drawn in **PlantUML** with UML notation (`.puml` source and `.png` in each folder):

- use case diagram – [diagrams/usecases/](diagrams/usecases/AB_use-cases.md)
- **5 sequence diagrams**, one per use case (UC1–UC3 together), each with a description – [diagrams/sequences/](diagrams/sequences/README.md)
- **8 class diagrams**, one per service + the shared code – [diagrams/classes/](diagrams/classes/README.md)
- 3 component diagrams with interfaces (ball-and-socket): services, database, monitoring – [diagrams/components/](diagrams/components/README.md)
- deployment diagram: Kubernetes nodes, regions, CI/CD – [diagrams/deployment/](diagrams/deployment/README.md)
- database schema (ER) – [diagrams/db_schema/](diagrams/db_schema/README.md)
- architecture overview, not UML: three flows – [diagrams/overview/](diagrams/overview/README.md)

**Our diagrams in the 4+1 view model**

The course (exercise 6-uml) describes an architecture with the **4+1 views**. Every view is covered by
one kind of our diagrams:

| 4+1 view | What it shows | Our diagram |
| --- | --- | --- |
| **Scenarios (+1)** | what the users and actors do with the system | use case diagram UC1–UC7 ([`diagrams/usecases/`](diagrams/usecases/AB_use-cases.md)) |
| **Logical** | the parts of the system and their interfaces | component diagram ([`diagrams/components/`](diagrams/components/README.md)), ER diagram of the data ([`diagrams/db_schema/`](diagrams/db_schema/README.md)) |
| **Process** | what runs at the same time and how it talks (Kafka, calls) | architecture overview, not UML ([`diagrams/overview/`](diagrams/overview/README.md)), sequence diagrams of the use cases ([`diagrams/sequences/`](diagrams/sequences/README.md)) |
| **Development** | the code: modules, classes, packages | class diagrams per service ([`diagrams/classes/`](diagrams/classes/README.md)) |
| **Physical** | where it runs: Kubernetes nodes, regions AT / NO / PL, pods, CI/CD | deployment diagram ([`diagrams/deployment/`](diagrams/deployment/README.md)), manifests in [`k8s/`](k8s/README.md) |

The same diagrams also cover the levels of the **C4 model**: Context = use case diagram,
Containers = architecture overview (not UML), deployment diagram, Components = component diagram, Code = class diagrams.

---

## 4. Sustainability and deployment

### 4.1 Deployment strategy

- **Containers on Kubernetes:** every service is a container, deployed with one manifest per service in [k8s/](k8s/README.md). Locally we run **kind** with 4 nodes: a control plane and 3 workers labelled with the regions **AT / NO / PL** (simulated regions with different carbon intensity).
- **Autoscaling:** a HorizontalPodAutoscaler scales the apnea-detector from 1 to 3 pods when many nights arrive at once. Measured: 1 → 3 pods, 2018 / 2018 minutes analysed ([doc/nfr-results.md](doc/nfr-results.md)).
- **Self-healing:** if a detector pod is deleted, Kubernetes starts a new one and it continues from the last Kafka offset.
- **Google Cloud:** the same scripts run on one Compute Engine VM (`apnea-vm`, `e2-standard-4`, Spot) in **europe-north1 (Finland)**: about 39 gCO₂/kWh and 98 % carbon-free energy, compared to about 643 gCO₂/kWh in Warsaw. One Spot VM costs almost nothing when it is stopped. Why we chose this over other options: [ADR 0015](ADR/0015-gcp-deployment-on-one-vm-with-kind.md), guide: [doc/deployment_gcp/](doc/deployment_gcp/README.md).

![Headlamp: nodes with regions](doc/img/headlamp-nodes.png)

Autoscaling 1 → 3
![Autoscaling 1 → 3](doc/img/hpa-scaling.png)


### 4.2 Carbon footprint assessment

We measure the CO₂ of every part that uses energy ([ADR 0010](ADR/0010-how-we-measure-co2.md)):

- **Training:** CodeCarbon measures every training run, the value is saved in the table `model_versions`.
- **One night in the detector:** CPU time × CPU power × carbon intensity of the region.
- **LLM summary:** run time of Ollama × power × carbon intensity.

Grafana ("AI & carbon") shows gCO₂ per night, per LLM summary and per hour. The measured values per step are in [doc/co2-tradeoffs.md](doc/co2-tradeoffs.md).

![Grafana AI & carbon, day](doc/img/grafana-carbon-day.png)

### 4.3 Dynamic behaviour: the system adapts to the carbon intensity

The `carbon-scheduler` simulates the carbon intensity of AT / NO / PL and changes the system on its own:

| Situation | What the system does |
| --- | --- |
| Low carbon (day) | detector in the cleanest region, max 3 pods, analysis runs, training allowed |
| High carbon (night) | detector **moves** to the cleanest node, max **1 pod**, analysis **pauses** and the nights wait in Kafka |
| High carbon and 08:00 close | detector switches to the **fast model**, so the deadline holds |
| Urgent alert | always runs at once, in every mode |

Every decision is logged with its reason in the table `carbon_decisions`. You can switch the states yourself with `bash scripts/demo.sh day | night | train | status` ([RUN.md](RUN.md), section 2).

![demo.sh status](doc/img/demo-status.png)
![Grafana AI & carbon, night](doc/img/grafana-carbon-night.png)

### 4.4 Sustainability trade-offs

- **Waiting vs. deadline:** we save CO₂ by waiting for cleaner electricity, but never after 08:00 and never for alerts.
- **Fast vs. accurate model:** the fast model uses less CPU but has a lower F1. [scripts/compare_models.py](scripts/compare_models.py) measures F1, CPU and gCO₂ of both models.
- **LLM summary:** it is the most expensive step per night, so it can be turned off with `USE_LLM=0`; the result is still saved without the summary.
- **Cost:** one Spot VM instead of a managed cluster.

Numbers and discussion: [doc/co2-tradeoffs.md](doc/co2-tradeoffs.md).

![CO2 saved vs F1 lost](doc/img/co2-vs-f1.png)

---

## 5. Operations, observability and CI/CD

### 5.1 CI/CD pipeline

We use **GitHub Actions** with 13 workflows in [.github/workflows/](.github/workflows/) ([ADR 0014](ADR/0014-container-registry-and-cd.md)):

- **CI, one workflow per service:** on every push that changes a service, its tests run and its Docker image is built.
- **CD ([cd.yml](.github/workflows/cd.yml)):** on `main` it trains the start model, runs the **F1 gate** (if F1 is below the threshold, nothing is built), builds all images and pushes them to the GitHub container registry, then deploys them if a cluster is configured.
- **Other checks:** `k8s-base.yml` tests the Kubernetes manifests, `k8s-e2e.yml` installs the base on a cluster and runs the whole flow, `monitoring.yml` tests the Prometheus and Grafana files, `kafka-messages.yml` checks the messages against the schemas.

![GitHub Actions](doc/img/github-actions.png)

### 5.2 Monitoring and observability

- **Prometheus** collects metrics from all services ([monitoring/prometheus/](monitoring/prometheus/)).
- **Two Grafana dashboards** ([monitoring/grafana/dashboards/](monitoring/grafana/dashboards/)):
  - *System health*: services up, pods per service, Kafka lag, detector paused, alert latency.
  - *AI & carbon*: model confidence, uncertain minutes, share of event minutes, gCO₂ per night / LLM summary / hour, carbon mode, carbon intensity per region.
- **Alert rules** for our goals ([monitoring/prometheus/rules/](monitoring/prometheus/rules/)): `ServiceDown`, `AlertPathLag`, `AlertLatencyHigh`, `AlertsDropped`, `ModelConfidenceDrift`, `ModelLowConfidence`, `ApneaEventShareDrift`, `DetectorPausedLong`, `DetectorLagHigh`, `DeadlineMissed`, `SimulatorDeliveryFailed`.
- **Measured results** of the non-functional requirements: [doc/nfr-results.md](doc/nfr-results.md).
- **Kubernetes view:** Headlamp and k9s for pods, nodes, events and logs.

![Grafana System health](doc/img/grafana-system-health.png)
![Prometheus: CO2 of the detector](doc/img/prometheus-co2.png)

---

## 6. About the project and use cases

**Situation.** People who might have sleep apnea often wait months for a night in a sleep lab. Instead, they could take a small device home that measures their oxygen level (SpO₂) and breathing during the night. In our project five demo patients (P01–P05) send real night recordings from the open PhysioNet UCDDB dataset, played back by a simulator.

**System.** The device data goes through Kafka to an AI service that finds apnea events. Then we calculate the AHI (apnea-hypopnea index, events per hour) and sort the patient into *normal, mild, moderate* or *severe*. The doctor sees the results on a dashboard and approves each one. If the oxygen level drops too low, the doctor gets an alert right away.

**Why we chose this topic.** It is a real medical problem and easy to explain. Its time constraints make it a good example for a carbon-aware system (see *Key idea* above).

**Out of scope:** login for patients and doctors, sending reports to patients, therapy monitoring.

**Use cases**

The actors are outside our system: the home device, the doctor, the external carbon intensity source and our team as operators. The carbon scheduler and Kubernetes are parts of the system, so they are not actors.

| # | Use case | Actor | Description |
| --- | --- | --- | --- |
| UC1 | Upload night recording | Home device (simulated) | The device sends the SpO₂ and breathing data of a night minute by minute. Each patient sends several nights. The raw night is saved. |
| UC2 | Screen night | Carbon intensity source (secondary) | The system finds apnea events, calculates the AHI and severity and saves the result. The carbon mode decides when the analysis runs (before 08:00) and if the fast or the accurate model is used. The CO₂ of each analysis is measured. |
| UC3 | Raise urgent alert – `<<extend>>` UC2 | Doctor | Only when SpO₂ goes below 80 %: the doctor gets an alert right away. Alerts never wait for low-carbon electricity. |
| UC4 | Review & approve result | Doctor | The doctor sees the patients sorted by severity, opens a report with the SpO₂ chart and the AHI trend over the patient's previous nights, and approves or corrects the result. Every decision is logged. |
| UC5 | Adapt to carbon intensity | Carbon intensity source | When the (simulated) carbon intensity changes, the system changes its behaviour: it delays the analysis, switches between the fast and the accurate model, lowers the maximum number of detector pods and moves the detector to a node in a cleaner (simulated) region (AT / NO / PL). |
| UC6 | Monitor system & footprint | Operator / Team | The team sees the system health (latency, Kafka lag, pods) and the AI behaviour (model used, confidence, events per hour, CO₂ per night). It gets a warning when the model drifts or its confidence drops. |
| UC7 | Retrain model | Operator / Team, Carbon intensity source | The team starts a new training of the AI model. The training runs only in a low-carbon window, the new model version is used only if its F1 score is above our threshold. |

**Non-functional requirements**

- **Scalability:** when many nights arrive at the same time, Kubernetes scales the apnea-detector from 1 to 3 pods and back (this was UC6 "Scale under load" before; it is a quality requirement, not a use case).
- **Alert latency:** an urgent alert reaches the doctor within 5 seconds, in every carbon mode.
- **Deadline:** every night is analysed before 08:00.
- **No data loss:** a night is not lost when a service or one Kafka broker stops.
- **Measured footprint:** the CO₂ of every training is measured with CodeCarbon, the CO₂ of every analysed night is estimated from its CPU time, the CPU power and the carbon intensity of the region (only the energy inside the containers).

---

## 7. Work split

In the order we built it: design → data → model → services → containers and CI/CD → Kubernetes → monitoring and carbon → demo.

The whole system runs on kind and on one Google Cloud VM (ADR 0015), with the alert path, the doctor-dashboard, the carbon-aware
behaviour, monitoring and CI/CD. Still to measure: a Kafka broker restart without data loss ([doc/nfr-results.md](doc/nfr-results.md)).

### 1. Design

| Task | Owner |
| --- | --- |
| Use cases, non-functional requirements | both |
| ADRs 0001–0009 ([ADR/](ADR/README.md)), incl. 0008 (one feature code for training and live) and 0009 (LLM summary with a small local model) | both |
| ADR 0010 (how we measure CO₂), 0011 (open PhysioNet data), 0012 (at-least-once delivery, idempotent consumers), 0013 (start model in the detector image, new models through `model_versions`), 0014 (container registry and CD), 0015 (Google Cloud on one VM with kind) | Aliénor |
| Use case diagram | both |
| Database schema (ER diagram) + [doc/database-tables.md](doc/database-tables.md) | both |
| Sequence diagrams UC1–UC3 (one diagram), UC6, UC7 ([`diagrams/sequences/`](diagrams/sequences/README.md)) | both / Barbara |
| Sequence diagrams UC4, UC5 ([`diagrams/sequences/`](diagrams/sequences/README.md)) | Aliénor |
| Class diagrams of apnea-detector, ahi-triage, model-trainer, doctor-dashboard ([`diagrams/classes/`](diagrams/classes/README.md)) | Barbara |
| Class diagrams of device-simulator, alert-check + alert-service, carbon-scheduler ([`diagrams/classes/`](diagrams/classes/README.md)) | Aliénor |
| Common class diagram ([`class-common`](diagrams/classes/B_class-common.puml): `features.py`, `fast_model.py`) | Barbara |
| Architecture overview, not UML ([`diagrams/overview/`](diagrams/overview/README.md)) | Barbara |
| Component diagram with interfaces ([`diagrams/components/`](diagrams/components/README.md)) | both |
| Deployment diagram in UML notation (Kubernetes, regions, CI/CD) ([`diagrams/deployment/`](diagrams/deployment/README.md)) | both |
| C4 / 4+1 views: a table that maps our diagrams to the views of the course (6-uml), see [3.3 UML diagrams](#33-uml-diagrams) | both |

### 2. Data, database and Kafka

| Task | Owner |
| --- | --- |
| Data pipeline `data/01_download.py`, `02_clean.py` ([DATA.md](data/DATA.md)) | Barbara |
| Tables `raw_nights`, `results`, `model_versions` | Barbara |
| Tables `patients`, `alerts`, `decisions`, `carbon_decisions`, DB users (`08_create_users.sql`), demo patients (`09_insert_demo_patients.sql`) | Aliénor |
| Kafka topics and JSON schemas ([kafka/](kafka/README.md)) | both |
| Message builder `apnea-events` | Barbara |
| Message builders `raw-signals`, `alerts`, `carbon-signal` | Aliénor |
| Tests of the message builders `raw-signals`, `alerts`, `carbon-signal` and of the 4 example messages (`tests/data/test_kafka_messages.py`) | Aliénor |
| Tests of the message builder `apnea-events` (`tests/data/test_result_messages.py`) | Barbara |
| Topic `night-results` removed: nobody read it, the dashboard reads the table `results` (professor feedback UC4) | Barbara |
| `docker-compose.yml` (PostgreSQL, Kafka, topics) | Aliénor |
| Notebook `pipeline_walkthrough.ipynb`: one night through all services | Aliénor |
| Notebooks: move `explore_db.ipynb` to `notebooks/`, update the walkthrough text, do not overwrite `models/` | Aliénor |
| Data privacy and retention: pseudonyms, what is stored where and for how long (Kafka 7 days, PostgreSQL) ([doc/data-privacy.md](doc/data-privacy.md), `db/maintenance/retention.sql`) | Aliénor |

### 3. AI model

| Task | Owner |
| --- | --- |
| Shared per-minute features `services/common/features.py` | Barbara |
| Accurate model (F1 0.906 on held-out Apnea-ECG) | Barbara |
| Fast model as a rule (SpO₂ drop ≥ 3 % in this or the previous minute, `services/common/fast_model.py`): F1 0.832 on the held-out nights (gate ≥ 0.80), used by the detector in its fast mode | Aliénor |
| Run `notebooks/pipeline_walkthrough.ipynb` again so parts 4 and 5 show the fast model | Aliénor |
| Model comparison script: F1, run time and gCO₂ of the accurate model, a small tree and the rule (`scripts/compare_models.py`, [doc/co2-tradeoffs.md](doc/co2-tradeoffs.md)) | Aliénor |

### 4. Services

| Task | Owner |
| --- | --- |
| `device-simulator` (UC1, normal / speed / burst modes) | Aliénor |
| `apnea-detector` (UC2, UC5) | Barbara |
| Detector without its own alert loop: one alert path, only `alert-check` (UC3, ADR 0002) | Barbara |
| Trained model reaches the detector: model file in `model_versions`, F1 gate in the training Job, detector loads the newest approved model (UC7, ADR 0013) | Barbara |
| `alert-check` as its own service (UC3, consumer group `alert-check`, never paused) | Aliénor |
| `ahi-triage` (UC2) | Barbara |
| LLM summary for the doctor in `ahi-triage` with local Ollama (UC2 step 8) | Barbara |
| `alert-service` (UC3): `alerts` topic → table `alerts`, double alerts skipped, latency in `/metrics` | Aliénor |
| Grouped alerts: at most 1 per 10 min per patient (`GROUP_MINUTES` in alert-service) | Aliénor |
| `carbon-scheduler` (UC5, regions AT / NO / PL, `carbon-signal`, `carbon_decisions`) | Aliénor |
| `model-trainer` + F1 gate (UC7) | Barbara |
| `carbon_wait.py`: training checks for `low_carbon` on `carbon-signal` (UC7, A2) | Barbara |
| Training in a low-carbon window without waiting: suspended CronJob = template, the carbon-scheduler starts the Job (ADR 0005) | Barbara |
| `doctor-dashboard` (UC3, UC4, Streamlit, `services/doctor-dashboard/`), tests incl. a real PostgreSQL | Barbara |

### 5. Containers and CI/CD

| Task | Owner |
| --- | --- |
| Dockerfiles of apnea-detector, ahi-triage, model-trainer | Barbara |
| Dockerfile of device-simulator | Aliénor |
| device-simulator Dockerfile builds from git only (generate the demo messages in the image) | Aliénor |
| Dockerfiles of alert-check, alert-service, carbon-scheduler (+ all three in `docker-compose.yml`) | Aliénor |
| Dockerfile of doctor-dashboard, K8s manifest (`k8s/doctor-dashboard.yaml`), docker compose, CI (`doctor-dashboard.yml`) | Barbara |
| CI: tests of apnea-detector, ahi-triage, model-trainer | Barbara |
| CI: F1 gate in GitHub Actions (`model-trainer.yml`) | Barbara |
| CI: tests of device-simulator | Aliénor |
| CI: run the message builder tests (`tests/data`, workflow `kafka-messages`) | Aliénor |
| CI: tests of alert-check, alert-service, carbon-scheduler (one workflow each, + image build) | Aliénor |
| CD: build and push images to the registry, deploy (`cd.yml`, ghcr.io, ADR 0014; train + F1 gate first, deploy only with the secret `KUBE_CONFIG`) | Barbara |

### 6. Kubernetes

| Task | Owner |
| --- | --- |
| Base: Kafka (Strimzi), PostgreSQL, node labels AT / NO / PL ([k8s/base/](k8s/base/install.sh), [k8s/kind/cluster.yaml](k8s/kind/cluster.yaml)) | Aliénor |
| apnea-detector Deployment + HPA (1–3 pods), ahi-triage Deployment ([k8s/](k8s/README.md)) | Barbara |
| model-trainer: suspended CronJob (template of the training Job) + PVC for the models, DB and LLM Secrets | Barbara |
| Kafka topics in Kubernetes (KafkaTopic resources), device-simulator as a Job (`k8s/jobs/device-simulator.yaml`), Deployments of Aliénor's other services (`k8s/alert-check.yaml`, `alert-service.yaml`, `carbon-scheduler.yaml`, `doctor-dashboard.yaml`) | Aliénor |
| Carbon-aware redeployment and scaling (UC5, ADR 0004): carbon-scheduler patches the detector's node affinity and the HPA maximum (RBAC: only these two objects of the detector) | Aliénor |
| Carbon-aware training (UC5, UC7, ADR 0005): in low carbon the carbon-scheduler starts a Job from the CronJob model-trainer when the newest model is older than 7 days (RBAC: read that CronJob, create Jobs) | Barbara |
| Local cluster on kind (`k8s/kind/cluster.yaml`, `k8s/base/install.sh`, `k8s/apps.sh`), Google Cloud on one VM with kind ([ADR 0015](ADR/0015-gcp-deployment-on-one-vm-with-kind.md), [doc/deployment_gcp/](doc/deployment_gcp/README.md)) | both |

### 7. Monitoring and carbon footprint

| Task | Owner |
| --- | --- |
| Prometheus `/metrics` in apnea-detector (8000) and ahi-triage (8001) | Barbara |
| CO₂ per night in apnea-detector (CPU time × power × carbon intensity), CodeCarbon in model-trainer | Barbara |
| CO₂ of every LLM call (`llm_gco2`, ADR 0009) | Barbara |
| Prometheus + Grafana dashboard "System health" (compose profile `monitoring`, `k8s/monitoring/`, rules tested with `promtool`) | Aliénor |
| Prometheus `/metrics` in alert-check, alert-service (alert latency < 5 s), carbon-scheduler | Aliénor |
| Prometheus `/metrics` in device-simulator (8005) | Aliénor |
| Kafka exporter: lag of the nights waiting in Kafka (ADR 0006) | Aliénor |
| Grafana dashboard "AI & carbon" ([monitoring/](monitoring/README.md)) | Barbara |
| Carbon-aware model switching: carbon-scheduler sends the mode, the detector switches to the fast model | Aliénor |
| Grafana shows the CO₂ saved against the F1 lost ("System health", row Trade-off) | Aliénor |
| UC6: drift and low-confidence warnings (Prometheus rules, tested with `promtool`) | both |
