# Kubernetes manifests

Plain YAML, one file per service, applied with `kubectl apply -f`. Locally on kind, and on Google Cloud on one VM with kind ([ADR 0015](../ADR/0015-gcp-deployment-on-one-vm-with-kind.md), [doc/deployment_gcp/](../doc/deployment_gcp/README.md)).
A GKE setup with the same files and a few changes (3 Kafka brokers, ghcr.io images) is planned but not used for the demo: [gke/README.md](gke/README.md), architecture in [doc/gcp-architecture.md](../doc/gcp-architecture.md).

| File | What | Owner |
|---|---|---|
| `apnea-config.yaml` | ConfigMap `apnea-config` (Kafka address, deadline, demo clock), Secret `apnea-db` (one DB URL per service, ADR 0007), Secret `llm-api` (empty for now) | Barbara |
| `apnea-detector.yaml` | Deployment, Service (`/metrics` 8000), HPA 1–3 pods on CPU 70 %, preferred node region for the carbon-scheduler (ADR 0003, 0004) | Barbara |
| `ahi-triage.yaml` | Deployment with exactly 1 pod (open nights are in memory), Service (`/metrics` 8001) | Barbara |
| `doctor-dashboard.yaml` | Deployment + Service (Streamlit 8501; `kubectl port-forward service/doctor-dashboard 8501:8501`), DB user `doctor_dashboard` | Barbara |
| `model-trainer.yaml` | suspended CronJob = template of the training Job, started by the carbon-scheduler in a low-carbon window; `concurrencyPolicy: Forbid`, PVC `models` for the trained files (ADR 0005) | Barbara |
| `apps.sh` | Barbara's part on kind, after the base: trains `models/model.joblib` if it is missing or not the start model `accurate-v0`, builds and loads the images of all services, installs metrics-server (for the HPA), applies `k8s/*.yaml`, waits for the rollouts | Barbara |
| `e2e.sh` | end-to-end check: device-simulator Job (burst) → apnea-detector → ahi-triage → table `results`; checks the Kafka offsets, `raw_nights`, `results` and `/metrics`, fails when a step is missing. The workflow `k8s-e2e` runs base + `apps.sh` + `e2e.sh` on kind | Barbara |
| `kind/cluster.yaml` | kind cluster `apnea`: 1 control plane + 3 workers with the label `region` = AT / NO / PL (ADR 0004) | Aliénor |
| `base/install.sh` | installs the K8s base in this order: region labels (if missing), Strimzi operator, ConfigMap `db-init` from `db/init/`, PostgreSQL, Kafka, topics; waits until each is ready | Aliénor |
| `base/kafka.yaml` | Strimzi Kafka cluster `apnea` (KRaft, 1 node = broker + controller, API `kafka.strimzi.io/v1`), Topic Operator | Aliénor |
| `base/kafka-topics.yaml` | the 4 KafkaTopic resources: `raw-signals` (3 partitions), `alerts`, `apnea-events`, `carbon-signal` | Aliénor |
| `base/postgres.yaml` | PostgreSQL 16 StatefulSet + Service `postgres:5432`, `db/init/*.sql` mounted from the ConfigMap `db-init` | Aliénor |
| `jobs/device-simulator.yaml` | Job: sends the 5 demo nights once (UC1). In its own folder so `kubectl apply -f k8s/` does not start it | Aliénor |
| `alert-check.yaml` | Deployment + Service (`/metrics` 8002): own consumer group, never paused, no node affinity and no HPA (ADR 0002) | Aliénor |
| `alert-service.yaml` | Deployment + Service (`/metrics` 8003): `alerts` → table `alerts`, at most 1 alert per night in 10 min (`GROUP_MINUTES`) | Aliénor |
| `carbon-scheduler.yaml` | Deployment (exactly 1 pod) + Service (`/metrics` 8004) + ServiceAccount / Role / RoleBinding: may only `get` / `patch` the Deployment and the HPA `apnea-detector` (`K8S_ACTUATE=1`, ADR 0004) | Aliénor |
| `monitoring/install.sh` | ConfigMaps from `monitoring/` (the same files as docker compose), then Prometheus, Grafana, Kafka exporter; new files → new pods | Aliénor |
| `monitoring/prometheus.yaml` | Prometheus (finds pods with `prometheus.io/scrape`, job = label `app`, 8 days of data for the `offset 1w` rules), Role to list pods | Aliénor |
| `monitoring/grafana.yaml` | Grafana with "System health" (home) and "AI & carbon" | Aliénor |
| `monitoring/kafka-exporter.yaml` | consumer lag per group (nights waiting in Kafka, ADR 0006) | Aliénor |

Addresses of the base (used in `apnea-config.yaml`):

- Kafka: `apnea-kafka-bootstrap:9092` (`KAFKA_BOOTSTRAP`). Strimzi names the Service
  `<cluster name>-kafka-bootstrap`. docker compose still uses `kafka:29092`.
- PostgreSQL: `postgres:5432`, database `sleep_apnea` (Secret `apnea-db`).

`tests/k8s` checks that these addresses, the topics and the labels fit together
(`pytest tests/k8s`, no cluster needed). The workflow `k8s-base` also runs everything on kind.

## Run on kind

Three scripts, in this order (bash; on Windows Git Bash):

```
kind create cluster --config k8s/kind/cluster.yaml     # cluster "apnea" with the 3 region nodes
bash k8s/base/install.sh                               # Strimzi, Kafka + topics, PostgreSQL (~3-5 min)
bash k8s/apps.sh                                       # images, metrics-server, all services, model-trainer
bash k8s/e2e.sh                                        # 5 demo nights -> results, fails if a step is missing
bash k8s/monitoring/install.sh                         # Prometheus, Grafana, Kafka exporter
kubectl port-forward svc/grafana 3000:3000             # http://localhost:3000 ("System health")
```

`USE_LLM=0 bash k8s/apps.sh` turns the LLM summary off (no Ollama on the laptop). `BURST=0 bash k8s/e2e.sh`
sends the nights side by side instead of all at once (~7 min). The same steps by hand:

```
kind create cluster --config k8s/kind/cluster.yaml     # cluster "apnea" with the 3 region nodes
bash k8s/base/install.sh                               # Strimzi, Kafka + topics, PostgreSQL (~3-5 min)
python services/model-trainer/train.py --no-db
docker build -f services/apnea-detector/Dockerfile -t apnea-detector:dev .
docker build -f services/ahi-triage/Dockerfile -t ahi-triage:dev .
docker build -f services/model-trainer/Dockerfile -t model-trainer:dev .
docker build -f services/device-simulator/Dockerfile -t device-simulator:dev .
kind load docker-image apnea-detector:dev ahi-triage:dev model-trainer:dev device-simulator:dev --name apnea
kubectl apply -f k8s/
kubectl get pods,hpa,cronjob
kubectl apply -f k8s/jobs/device-simulator.yaml       # send the 5 demo nights
kubectl logs -f job/device-simulator
```

On Windows run `install.sh` in Git Bash. Without bash, the same steps by hand:

```
kubectl label node apnea-worker region=AT; kubectl label node apnea-worker2 region=NO; kubectl label node apnea-worker3 region=PL   # only if not made from kind/cluster.yaml
kubectl apply --server-side -f "https://strimzi.io/install/latest?namespace=default"
kubectl create configmap db-init --from-file=db/init/ --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f k8s/base/postgres.yaml -f k8s/base/kafka.yaml
kubectl wait kafka/apnea --for=condition=Ready --timeout=10m
kubectl apply -f k8s/base/kafka-topics.yaml
kubectl get kafkatopic                                 # all 5 READY True
```

Pin the Strimzi version with `STRIMZI_VERSION=1.0.0 bash k8s/base/install.sh` (default: latest;
the manifests use the v1 API, Strimzi 0.49 or newer). Check the database:
`kubectl exec -it postgres-0 -- psql -U postgres -d sleep_apnea -c "select * from patients"`.

The HPA needs metrics-server (not in kind by default, `k8s/apps.sh` installs it). Start a training by hand:
`kubectl create job --from=cronjob/model-trainer model-trainer-manual`.
Delete the cluster when you do not need it (saves energy): `kind delete cluster --name apnea`.

## Carbon-aware parts (UC5)

- The carbon-scheduler (`K8S_ACTUATE=1`) changes `maxReplicas` of the HPA `apnea-detector`
  (`MAX_PODS_HIGH` = 1 in `high_carbon`, `MAX_PODS_LOW` = 3 in `low_carbon`) and logs it as `scale` in `carbon_decisions`.
- It changes the `region` in the detector's node affinity to the cleanest region (a strategic merge patch,
  the same as `kubectl patch`). The changed pod template starts a rolling update: the new pod runs on
  the node of that region and continues from the last committed Kafka offset (ADR 0001).
- It only moves when another region is > 20 % cleaner and the last move is ≥ 15 simulated minutes ago (no ping-pong).
- RBAC: the ServiceAccount `carbon-scheduler` may only `get` / `patch` these two objects.
- The detector manifest starts in `NO`, the region the scheduler picks first, so `kubectl apply` is not followed by a move.
- Alerts never wait: alert-check has its own consumer group and is never moved or scaled (ADR 0002).

See it happen (demo: AT is dirty at night, so high carbon; one simulated minute per second):
```
kubectl set env deployment/carbon-scheduler REGIONS=AT,PL SPEED=60 START_TIME=22:00
kubectl logs -f deployment/carbon-scheduler          # move / pause / scale
kubectl get hpa apnea-detector -w                    # MAXPODS 3 -> 1
kubectl get pods -l app=apnea-detector -o wide -w    # NODE changes with the region
kubectl exec postgres-0 -- psql -U postgres -d sleep_apnea -c "select at, action, region, reason from carbon_decisions order by at desc limit 10"
```
