# device-simulator

UC1 (send night data). Owner: Aliénor.

Plays the home devices of the patients. Reads `kafka/messages/raw-signals/<night_id>.jsonl`
(made by [`data/03_to_kafka_messages.py`](../../data/03_to_kafka_messages.py)) and sends
**one `raw-signals` message per minute of night**, key = `patient_id`.
Every message is checked against the JSON schema before it is sent (ADR 0026).

## Modes

| Mode | Command | What happens |
|---|---|---|
| normal | `python services/device-simulator/main.py` | the 5 demo nights side by side (minute 0 of every night, then minute 1, ...), like patients sleeping at the same time |
| speed | `--speed 1` / `--speed 60` / `--speed 600` | one night-minute takes `60 / speed` seconds: 1 = real time (~7 h a night), 60 = one minute per second (~7 min), 600 = ~40 s |
| burst | `--burst` (= `--speed 0`) | everything at once, no waiting: fills `raw-signals` to test scaling (ADR 0001) |
| copies | `--burst --copies 4` | each night 4 times with a new `night_id` (`ucddb025`, `ucddb025-2`, ...), here 20 nights |
| dry run | `--dry-run` | prints one line per message, no Kafka |

Choose nights: `main.py ucddb025 ucddb010`, or `--all` for every file (33 nights).
Only the 5 demo nights have a patient (`P01` … `P05`) in the database; the other nights
have their PhysioNet id as `patient_id`, so the detector cannot save them in `raw_nights`.

`sent_at` is set to the real send time; `--keep-time` keeps the time from the file
(22:00 UTC + minute).

The program ends when all nights are sent (exit code 1 if a message was invalid or
not delivered). Ctrl+C stops it cleanly.

## Run locally

```
python data/03_to_kafka_messages.py --split demo
pip install -r services/device-simulator/requirements.txt
docker compose up -d                                   # Kafka + the 4 topics
python services/device-simulator/main.py --speed 600
```

## Docker and Kubernetes

The image needs nothing generated first: its build makes the messages from `data/clean/`
(stage 1 runs `data/03_to_kafka_messages.py`), so it builds from a clean git checkout.
`--build-arg SPLIT=all` puts all 33 nights in the image (default `demo`).

```
docker build -f services/device-simulator/Dockerfile -t device-simulator:dev .
kind load docker-image device-simulator:dev --name apnea
kubectl apply -f k8s/jobs/device-simulator.yaml       # Kafka address from the ConfigMap apnea-config
```

The Job waits for Kafka, sends the nights once and ends (`backoffLimit: 0`, so a failure never
sends a night twice). Send again: `kubectl delete job device-simulator`, then apply again.
Settings (`SPEED`, `BURST`, `COPIES`, `NIGHTS`) are in the Job's `env`.

## Settings

Command line first; each option also has an environment variable (for Docker / Kubernetes).

| Option | Variable | Default |
|---|---|---|
| night ids | `NIGHTS` (`a,b,c`) | the 5 demo nights |
| `--all` | `ALL_NIGHTS=1` | off |
| `--speed` | `SPEED` | `60` |
| `--burst` | `BURST=1` | off |
| `--copies` | `COPIES` | `1` |
| `--keep-time` | `KEEP_TIME=1` | off |
| – | `KAFKA_BOOTSTRAP` | `localhost:9092` (`kafka:29092` inside Docker) |
| – | `TOPIC` | `raw-signals` |
| – | `MESSAGES_DIR` | `kafka/messages/raw-signals` |
| – | `SCHEMA_DIR` | `kafka/schemas` |
| – | `METRICS_PORT` | `8005` (`0` = no `/metrics`; never in `--dry-run`) |
| – | `METRICS_LINGER_S` | `0`: seconds `/metrics` stays up after the last message (the Job uses `30`, so Prometheus sees the final numbers) |

## Metrics (UC6, dashboard "System health")

| Metric | Meaning |
|---|---|
| `simulator_messages_sent_total` | `raw-signals` messages handed to Kafka |
| `simulator_messages_confirmed_total` / `simulator_messages_failed_total` | what Kafka confirmed / refused |
| `simulator_messages_invalid_total` | messages not sent: schema error |
| `simulator_night_minute` | night-minute being sent now |
| `simulator_nights` | nights sent side by side |

## Tests

`pytest tests/device-simulator` (no Kafka needed).
