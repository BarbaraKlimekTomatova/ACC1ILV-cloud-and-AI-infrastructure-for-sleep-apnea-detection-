# apnea-detector

UC2 (screen night) and UC5 (carbon-aware). Owner: Barbara.

Urgent alerts (UC3) are not sent by the detector: only `alert-check` sends to `alerts` (ADR 0002).

Everything is in `detector.py`, start with `python services/apnea-detector/detector.py`:

1. the logic (carbon rule, demo clock, models, analysis), no Kafka and no database,
   so the tests run without them
2. Kafka (three loops), the model loop (`model_versions`), the table `raw_nights`, Prometheus metrics and the start

**Python 3.12, 3.13 or 3.14** (Docker and CI use 3.12). Not 3.11 (numpy 2.5 needs 3.12+) and not
3.15 (confluent-kafka has no wheel for it yet).

## How it works

| Loop | Consumer group | Paused? | Does |
|---|---|---|---|
| store | `apnea-raw-store` | never (ADR 0002) | creates the `raw_nights` row at minute 0 (alert-service needs it), then saves every minute |
| carbon | – | – | reads the newest `carbon-signal` |
| model | – (PostgreSQL) | – | every `MODEL_CHECK_S`: newest `approved` model in `model_versions` → used for the next minutes |
| analysis | `apnea-detector` | yes (ADR 0003) | `NightFeatures` + model → one `apnea-events` per minute |

| carbon mode | time (Europe/Vienna) | analysis | `event` |
|---|---|---|---|
| `low_carbon` | any | accurate model | apnea / hypopnea / normal |
| `high_carbon` | more than 2 h before 08:00 | pause, minutes wait in Kafka | – |
| `high_carbon` | 2 h or less before 08:00 | fast model | apnea_or_hypopnea / normal |
| `high_carbon` | after 08:00, before 20:00 (night is late) | fast model | apnea_or_hypopnea / normal |

- `kwh` / `gco2` are only on the last minute, for the whole night: CPU seconds × `CPU_WATTS`,
  CO₂ with the `carbon_intensity` of `carbon-signal` (CodeCarbon cannot measure steps of milliseconds).
- Kafka delivers at least once: a minute that was already analysed or saved is skipped.
  ahi-triage should also count each `(night_id, minute)` only once.
- A pod that starts in the middle of a night begins with an empty history; after 5 minutes the
  baselines are normal again.

## Demo

- **Clock:** `DEMO_TIME=23:00` (night: `high_carbon` → pause) or `DEMO_TIME=06:30`
  (morning: `high_carbon` → fast model). The clock runs on from that time. Restart the detector after a change.
- **Carbon mode:** send `low_carbon` / `high_carbon` to the `carbon-signal` topic, no restart needed.

## Run locally

```
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r services/apnea-detector/requirements.txt pytest==8.3.4
docker compose up -d
python services/model-trainer/train.py --no-db
python services/apnea-detector/detector.py
```

Docker: `docker compose --profile detector up --build apnea-detector`.

## Kubernetes (kind)

[`k8s/apnea-detector.yaml`](../../k8s/apnea-detector.yaml): Deployment, Service for `/metrics` and HPA 1–3 pods
(CPU 70 %). The node affinity prefers the node with label `region` = AT; the carbon-scheduler changes it
to the cleanest region (ADR 0004). Image `apnea-detector:dev`, loaded with `kind load docker-image`.
Start the cluster and deploy: [k8s/README.md](../../k8s/README.md).

## Settings (environment variables)

| Variable | Default |
|---|---|
| `KAFKA_BOOTSTRAP` | `localhost:9092` (`kafka:29092` in Docker and Kubernetes) |
| `DATABASE_URL` | `postgresql://apnea_detector:dev_apnea_detector@localhost:5432/sleep_apnea` |
| `USE_DB` | `1` (`0` = no `raw_nights`) |
| `MODEL_PATH` | `models/model.joblib` (built into the image, used until an approved model is in `model_versions`) |
| `MODEL_CHECK_S` | `300` (how often the model loop looks for a new approved model; `0` = never) |
| `DEFAULT_CARBON_MODE` / `DEFAULT_CARBON_INTENSITY` | `low_carbon` / `300`, until the first `carbon-signal` |
| `DEMO_TIME` | empty = real time |
| `DEADLINE` / `DEADLINE_MARGIN_MIN` / `TZ_DEADLINE` | `08:00` / `120` / `Europe/Vienna` |
| `NIGHT_START` | `20:00` (between 08:00 and this time a waiting night is late: fast model, no pause) |
| `REGION` | region of the node (AT / NO / PL); empty = region of `carbon-signal` |
| `CPU_WATTS` | `15` |
| `METRICS_PORT` | `8000` (Prometheus `/metrics`) |

## Models

- **accurate:** gradient boosting from model-trainer, apnea / hypopnea / normal, F1 0.906. At the start
  the file `MODEL_PATH` from the image; then the model loop takes the newest `approved` model from
  `model_versions.artifact` (UC7 → UC2). A model with other features is refused, the old one stays.
- **fast:** the rule `rule-v1` in [`services/common/fast_model.py`](../common/fast_model.py) (owner: Aliénor):
  an event when SpO₂ drops ≥ 3 % below the baseline in this or the previous minute. No training,
  F1 0.832 on the held-out nights (gate ≥ 0.80). Used in `high_carbon` close to 08:00.

## Prometheus metrics (`/metrics`, port 8000)

| Metric | What it shows |
|---|---|
| `detector_minutes_total{model, event}` | analysed minutes per model and event |
| `detector_confidence{model}` | histogram of the probability of the predicted event (UC6 A1: low confidence) |
| `detector_paused` | 1 while the analysis waits for low carbon |
| `detector_carbon_intensity` | gCO₂/kWh of the newest `carbon-signal` |
| `detector_gco2_total` | gCO₂ of the analysis (estimate) |
| `detector_model_swaps_total` | new approved models taken from `model_versions` |

## Tests

```
pytest tests/common tests/apnea-detector
```

The `raw_nights` test runs only with PostgreSQL (`docker compose up -d postgres`) and
`APNEA_TEST_DB=postgresql://apnea_detector:dev_apnea_detector@localhost:5432/sleep_apnea`.
