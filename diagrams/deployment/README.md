# Deployment diagram

Physical view of the 4+1 model (where it runs). Source (PlantUML): [AB_deployment.puml](AB_deployment.puml) · Image: [AB_deployment.png](AB_deployment.png). Owners: Aliénor, Barbara.

UML deployment notation: **nodes** (3D boxes; `<<device>>` = hardware, `<<executionEnvironment>>` = software that runs
other software, `<<node>>` = a Kubernetes node), **artifacts** deployed on them (container images, pods, Kubernetes
objects) and **communication paths** between the nodes with their protocol (HTTPS, TCP, HTTP). Pods that
Kubernetes may place on any worker are drawn in one execution environment; only the apnea-detector is bound to a
region by its node affinity, so it is drawn on the three region workers.

![Deployment](AB_deployment.png)

| Part | Where | Manifest / file |
| --- | --- | --- |
| Cluster | kind locally and on one Google Cloud VM (1 control plane + 3 workers, [ADR 0015](../../ADR/0015-gcp-deployment-on-one-vm-with-kind.md)); GKE is planned, not used for the demo ([doc/gcp-architecture.md](../../doc/gcp-architecture.md)) | `k8s/kind/cluster.yaml` |
| Regions AT / NO / PL | node label `region` on the 3 workers (simulated, ADR 0004) | `k8s/kind/cluster.yaml`, `k8s/base/install.sh` |
| apnea-detector | Deployment + HPA 1–3 pods, **preferred** node affinity to the region chosen by the carbon-scheduler; max 1 pod in high carbon | `k8s/apnea-detector.yaml` |
| carbon-scheduler | 1 pod, ServiceAccount with a Role that may only patch the detector Deployment and HPA, read the CronJob model-trainer and create Jobs | `k8s/carbon-scheduler.yaml` |
| Alert path | alert-check, alert-service: no affinity, no HPA, never moved or paused (ADR 0002) | `k8s/alert-check.yaml`, `k8s/alert-service.yaml` |
| ahi-triage, doctor-dashboard | 1 pod each | `k8s/ahi-triage.yaml`, `k8s/doctor-dashboard.yaml` |
| model-trainer | suspended CronJob = Job template; the carbon-scheduler starts the Job in a low-carbon window (UC7, ADR 0005), PVC `models` | `k8s/model-trainer.yaml` |
| device-simulator | Job, sends the 5 demo nights once | `k8s/jobs/device-simulator.yaml` |
| Kafka, PostgreSQL | Strimzi Kafka (KRaft, 1 broker, topics with 7 days retention), PostgreSQL StatefulSet with a 1 Gi PVC | `k8s/base/` |
| Monitoring | Prometheus (+ Role to list pods), Grafana, Kafka exporter | `k8s/monitoring/` |
| LLM | Ollama on the laptop, reached as `host.docker.internal` (ADR 0009) | `k8s/apnea-config.yaml` |
| CI/CD | GitHub Actions: tests per service; `cd.yml` trains + F1 gate, pushes 8 images to ghcr.io, deploys with `KUBE_CONFIG` (ADR 0013, ADR 0014) | `.github/workflows/` |

In the diagram the detector is drawn on NO (the cleanest region, where the scheduler puts it first) and on AT and PL, where it moves when that region becomes the cleanest.
On GKE (planned, not used for the demo, see ADR 0015) the three workers would become three small node pools with the same labels; nothing else changes.
