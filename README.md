# Home Sleep Apnea Screening – a carbon-aware AI system on Kubernetes

Course project for **ACC1ILV – Cloud and AI Infrastructure**
Team: Barbara Klimek Tomatova, Aliénor Franck de Préaumont

🧭 Decisions: [ADR/](ADR/README.md)

## 🌱 Key idea: carbon-aware screening

The night analysis is **not urgent**: the result only has to be ready for the doctor by **08:00** in the morning. So the system does not have to run it as soon as the data arrives. It can **wait for electricity with lower CO₂** (the nights wait safely in Kafka), and it can **switch between a fast and an accurate model** depending on the carbon intensity and the time left until 08:00.

**Urgent alerts are the exception:** when the oxygen level (SpO₂) drops below 80 %, the alert **always runs immediately** and reaches the doctor within 5 seconds, in every carbon mode. See [ADR 0002](ADR/0002-separate-alert-path-that-never-waits.md) and [ADR 0003](ADR/0003-carbon-aware-strategy.md).

---

## What the project is about

**Situation.** People who might have sleep apnea often wait months for a night in a sleep lab. Instead, they could take a small device home that measures their oxygen level (SpO₂) and breathing during the night. In our project five demo patients (P01–P05) send real night recordings from the open PhysioNet UCDDB dataset, played back by a simulator.

**System.** The device data goes through Kafka to an AI service that finds apnea events. Then we calculate the AHI (apnea-hypopnea index, events per hour) and sort the patient into *normal, mild, moderate* or *severe*. The doctor sees the results on a dashboard and approves each one. If the oxygen level drops too low, the doctor gets an alert right away.

**Why we chose this topic.** It is a real medical problem and easy to explain. Its time constraints make it a good example for a carbon-aware system (see *Key idea* above).

**Out of scope:** login for patients and doctors, sending reports to patients, therapy monitoring.

---

## Use cases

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

## Architecture

The flow of one night: `device-simulator` → **raw-signals** → `apnea-detector` → **apnea-events** → `ahi-triage` → table `results` → `doctor-dashboard`.

### Microservices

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

### Other components

| Component | Why we need it |
| --- | --- |
| **Kafka** | A buffer for time-shifting: nights wait safely until the electricity is cleaner, and alerts use their own consumer group so they never wait. Topics: `raw-signals`, `apnea-events`, `alerts`, `carbon-signal` (the result of a night is not a topic: it is in the table `results`, one topic less to run). See [ADR 0001](ADR/0001-kafka-as-a-buffer-for-time-shifting.md). |
| **PostgreSQL** | One database with 7 tables; each table is written by only one service ([ADR 0007](ADR/0007-one-postgresql-database-with-table-ownership.md), [doc/database-tables.md](doc/database-tables.md)). |
| **Kubernetes** | kind locally, GKE on Google Cloud ([possible GCP architecture](doc/gcp-architecture.md)). Nodes labelled AT / NO / PL (simulated regions), HPA for the detector. |
| **Prometheus + Grafana** | System health (latency, Kafka lag, pods) and AI behaviour (model, confidence, drift, CO₂). |
| **GitHub Actions** | Tests, builds and deploys the services; checks the F1 score of a new model before it is used. |

Compared to checkpoint 1 we removed **ZeroMQ** (alerts now go through Kafka) and **etcd** (the carbon mode is a Kafka topic), so every technology we keep has a clear reason.

### Technology choices

Small choices that are not architectural decisions: kind for local Kubernetes, real open data from PhysioNet (UCDDB for training and the demo, Apnea-ECG for the held-out test, see [data/DATA.md](data/DATA.md)), JSON messages checked against a JSON Schema, scikit-learn for the model, CodeCarbon for the CO₂ of training, Streamlit for the doctor dashboard.

---

## Diagrams

After the checkpoint 1 feedback we are redrawing all diagrams in **PlantUML** with UML notation:

- use case diagram (actors and use cases) – [`diagrams/usecases/`](diagrams/usecases/AB_use-cases.md)
- database schema (ER diagram) – `diagrams/db_schema/`, described in [doc/database-tables.md](doc/database-tables.md)
- sequence diagrams of all use cases (UC1–UC3 in one), each with its description – [`diagrams/sequences/`](diagrams/sequences/README.md)
- one class diagram for each service – [`diagrams/classes/`](diagrams/classes/README.md)
- architecture overview (not UML): data flow of one night, carbon control, model lifecycle – [`diagrams/overview/`](diagrams/overview/README.md)
- component diagram with interfaces (UML ball-and-socket) – [`diagrams/components/`](diagrams/components/README.md)
- deployment diagram (Kubernetes, regions, CI/CD) – [`diagrams/deployment/`](diagrams/deployment/README.md)

### Our diagrams in the 4+1 view model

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

## Architecture decisions

The 9 decisions that shape our architecture are in [ADR/](ADR/README.md).

---

## How to run

Setup, Kubernetes on kind, docker compose and tests: see **[RUN.md](RUN.md)**.

## Repository structure

```
ADR/                 architecture decision records
diagrams/usecases/   use case diagram (PlantUML)
diagrams/sequences/  sequence diagrams (PlantUML) + descriptions, overview in README.md
diagrams/classes/    one class diagram per service + services/common (PlantUML)
diagrams/overview/   architecture overview, not UML: three flows (PlantUML)
diagrams/components/ component diagrams with interfaces: services, database, monitoring (PlantUML)
diagrams/db_schema/  database schema (PlantUML)
diagrams/deployment/ deployment diagram: Kubernetes nodes, regions, CI/CD (PlantUML)
db/init/             PostgreSQL tables and users (SQL)
db/maintenance/      retention.sql: empties old raw signals, deletes old carbon decisions (doc/data-privacy.md)
kafka/               Kafka messages: schemas/ (rules), examples/ (one sample each), messages/ (generated, not committed)
doc/                 database tables, GCP architecture, model limits, NFR results, CO₂ trade-offs, data privacy
data/                data pipeline: 01_download.py, 02_clean.py, 03_to_kafka_messages.py; raw/ and clean/ nights (small .npz, in git)
services/<service>/  one folder per service: <service>.py, Dockerfile, requirements.txt, README.md
services/common/     features.py, shared by the detector and the model-trainer
tests/<service>/     unit tests (pytest, settings in pytest.ini)
models/              trained models (*.joblib, made by model-trainer, not committed)
.github/workflows/   CI, one workflow per service
k8s/                 Kubernetes manifests, one file per service (see k8s/README.md), k8s/monitoring/ Prometheus + Grafana
monitoring/          Prometheus config and rules (UC6 warnings), Grafana dashboards "AI & carbon" and "System health"
notebooks/           pipeline_walkthrough.ipynb: one real night through all services, without Kafka or Docker; explore_db.ipynb: look at the tables
scripts/             ahi_vs_clinical.py (doc/model-limits.md), compare_models.py (F1 / CPU / gCO₂, doc/co2-tradeoffs.md), compose-e2e.sh: whole flow in docker compose, demo.sh: day / night / training switches for the kind demo
```

## Work split

| | Barbara | Aliénor |
| --- | --- | --- |
| Services | apnea-detector, ahi-triage, model-trainer (+ F1 gate), doctor-dashboard, shared feature code | device-simulator, alert-check, alert-service, carbon-scheduler, fast model (rule), Kafka message builders |
| Data | data pipeline (PhysioNet), tables `raw_nights`, `results`, `model_versions`, topic `apnea-events` | tables `patients`, `alerts`, `decisions`, `carbon_decisions`, DB users, topics `raw-signals`, `alerts`, `carbon-signal` |
| Infrastructure | Kubernetes manifests of her services, GKE (`k8s/gke/`), CD (`cd.yml`) | `docker-compose.yml`, Kubernetes base (kind, Strimzi, PostgreSQL), Prometheus and Grafana, Kafka exporter |
| Design | use cases and ADRs 0001–0009 (together), sequence diagrams UC1–UC3 (together), UC6, UC7, ER, component and deployment diagrams (together), data flow, class diagrams of her services | use cases and ADRs 0001–0009 (together), ADRs 0010–0014, sequence diagrams UC1–UC3 (together), UC4, UC5, ER, component and deployment diagrams (together), class diagrams of her services |
