# Deployment diagram

Physical view of the 4+1 model (where it runs). Source (PlantUML): [28.11_A_deployment_v1.puml](28.11_A_deployment_v1.puml) · Image: [28.11_A_deployment_v1.png](28.11_A_deployment_v1.png). Owner: Aliénor.

![Deployment](28.11_A_deployment_v1.png)

| Part | Where | Manifest / file |
| --- | --- | --- |
| Cluster | kind locally (1 control plane + 3 workers), GKE later ([doc/gcp-architecture.md](../../doc/gcp-architecture.md)) | `k8s/kind/cluster.yaml` |
| Regions AT / NO / PL | node label `region` on the 3 workers (simulated, ADR 0004) | `k8s/kind/cluster.yaml`, `k8s/base/install.sh` |
| apnea-detector | Deployment + HPA 1–3 pods, **preferred** node affinity to the region chosen by the carbon-scheduler; max 1 pod in high carbon | `k8s/apnea-detector.yaml` |
| carbon-scheduler | 1 pod, ServiceAccount with a Role that may only patch the detector Deployment and HPA | `k8s/carbon-scheduler.yaml` |
| Alert path | alert-check, alert-service: no affinity, no HPA, never moved or paused (ADR 0002) | `k8s/alert-check.yaml`, `k8s/alert-service.yaml` |
| ahi-triage, doctor-dashboard | 1 pod each | `k8s/ahi-triage.yaml`, `k8s/doctor-dashboard.yaml` |
| model-trainer | CronJob Sunday 02:00, waits for `low_carbon` (UC7), PVC `models` | `k8s/model-trainer.yaml` |
| device-simulator | Job, sends the 5 demo nights once | `k8s/jobs/device-simulator.yaml` |
| Kafka, PostgreSQL | Strimzi Kafka (KRaft, 1 broker, topics with 7 days retention), PostgreSQL StatefulSet with a 1 Gi PVC | `k8s/base/` |
| Monitoring | Prometheus (+ Role to list pods), Grafana, Kafka exporter | `k8s/monitoring/` |
| LLM | Ollama on the laptop, reached as `host.docker.internal` (ADR 0009) | `k8s/apnea-config.yaml` |
| CI/CD | GitHub Actions: tests per service; `cd.yml` trains + F1 gate, pushes 8 images to ghcr.io, deploys with `KUBE_CONFIG` (ADR 0013, ADR 0014) | `.github/workflows/` |

In the diagram the detector is drawn on NO (where the scheduler puts it first) and once more on AT to show a move.
On GKE the three workers become three small node pools with the same labels; nothing else changes.
