# Data privacy and retention

Owner: Aliénor. What personal data the system has, where it is stored, who can read it and how long it stays.
SpO₂ and breathing of a night are **health data** (GDPR art. 9), so we keep as little as possible, as short as possible.

> Course project: every patient is fictional and every recording comes from open, de-identified research data
> (PhysioNet, [ADR 0011](../ADR/0011-open-physionet-data.md)). The rules below are what a real deployment would need;
> they are not legal advice.

## 1. Pseudonyms instead of names

| Who | Stored as | Never stored |
| --- | --- | --- |
| Patient | `patient_id` `P01` … `P05`, label `Patient 01` | name, address, insurance number, date of birth |
| Night | `night_id` (PhysioNet record id, e.g. `ucddb013`) | the real date of the recording |
| Doctor | pseudonym in `decisions.doctor`, e.g. `dr_demo` (`DOCTOR`) | name, e-mail (no login in this project) |

The link pseudonym → real person would live **outside** our system (in the clinic's patient file). Kafka keys
are the `patient_id`, so even the messages carry only pseudonyms. Age, sex, BMI and history of the demo
patients are invented (`db/init/09_insert_demo_patients.sql`).

## 2. What is stored where, and for how long

| Data | Where | Content | Kept | How it is deleted |
| --- | --- | --- | --- | --- |
| Raw minutes of a night | Kafka `raw-signals` | SpO₂ 1 Hz, airflow / chest / belly 4 Hz | **7 days** | `retention.ms = 604800000` on every topic ([k8s/base/kafka-topics.yaml](../k8s/base/kafka-topics.yaml), `docker-compose.yml`) |
| Events, alerts, carbon mode | Kafka `apnea-events`, `alerts`, `carbon-signal` | per-minute events, AHI, alert minutes | **7 days** | same |
| Whole night (signals) | PostgreSQL `raw_nights` | the same signals as one JSON array per signal | **90 days after the doctor reviewed the night** | [`db/maintenance/retention.sql`](../db/maintenance/retention.sql) empties the 4 arrays; the row stays because results, alerts and decisions point to it |
| Result of a night | `results` | AHI, severity, model, gCO₂, LLM summary | medical record | not deleted by the system (documentation duty of the doctor; in Austria 10 years, § 51 ÄrzteG) |
| Urgent alerts | `alerts` | night, minute, lowest SpO₂, times | medical record | as `results` |
| Doctor's decisions | `decisions` | approve / correct, comment | medical record (audit log) | never changed or deleted (INSERT only) |
| Patient card | `patients` | pseudonym + fictional data | as long as the patient is in the programme | read by the doctor of the patient after login (the demo has no login), written only by the admin seed |
| Carbon decisions | `carbon_decisions` | pause / resume / move / scale | 1 year | `retention.sql` (no personal data) |
| Model versions | `model_versions`, PVC `models`, detector image | model, F1, gCO₂ | as long as needed | no personal data: a model is trained on PhysioNet nights only |
| Metrics | Prometheus | counts and times (minutes, alerts, gCO₂, lag) | **8 days** (`--storage.tsdb.retention.time=8d`, a week for the drift rules) | Prometheus deletes old blocks |
| Logs | container logs (kubectl, docker) | night ids, minutes, SpO₂ of an alert | until the pod is replaced | no names in any log line |

Why 7 days in Kafka: a night may wait for low carbon until 08:00 (ADR 0001, 0003), and a week is enough
to replay the nights after a bug. Why 90 days for the signals: the doctor can open the SpO₂ chart again for
a follow-up, after that the result and the alert minutes are enough.

## 3. Who can read what

- **One database user per service** ([ADR 0007](../ADR/0007-one-postgresql-database-with-table-ownership.md),
  `db/init/08_create_users.sql`): every user reads all tables but writes only its own; no service user can
  delete. Only the admin (`postgres`) runs the retention script.
- **doctor-dashboard**: the only user interface; it shows pseudonyms and the patient card (fictional data) and writes only
  `decisions`. In a real deployment it would sit behind a login, so only the doctor of the patient sees the card.
- **LLM summary** ([ADR 0009](../ADR/0009-llm-summary-with-a-local-model.md)): a **local** model (Ollama), and
  the prompt has only the numbers of the night, no `patient_id`, so no health data leaves the system.
- **Passwords**: `dev_<user>` for local development only; in Kubernetes they come from the Secret `apnea-db`,
  which is not committed for GKE. The carbon-scheduler's Kubernetes rights are limited to the detector
  Deployment and HPA (RBAC, `k8s/carbon-scheduler.yaml`).
- **Grafana / Prometheus**: only counts and times, no signals, no patient ids in labels.

## 4. Data minimisation in the design

- The home device sends only what the model needs: SpO₂ and three breathing signals, no audio, no video, no location.
- Training and the F1 test use only open data; no patient night of the live system is used for training.
  (`model_versions.doctor_corrections_used` is 0 today; using doctor corrections later would need the consent of the patients.)
- The alert path stores one row per alert and groups alerts (at most 1 per night in 10 minutes), so the
  table holds the episodes, not every second.

## 5. Not covered (out of scope)

Consent management, the patient's right to see or delete their data (GDPR art. 15, 17), encryption at rest
of the PostgreSQL volume and TLS inside the cluster, backups and their retention. On GKE these would be:
CMEK disks, Strimzi TLS listeners, Cloud SQL backups with a retention policy ([doc/gcp-architecture.md](gcp-architecture.md)).
