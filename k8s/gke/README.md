# GKE (Google Cloud) deployment

The same system as on kind, on a GKE cluster in Google Cloud. Owner: Barbara.
Architecture and the reasons for the GCP choices: [doc/gcp-architecture.md](../../doc/gcp-architecture.md).

| File | What it does |
| --- | --- |
| `create-cluster.sh` | creates the cluster: pool `system` (3 × e2-standard-2) and pools `at`, `no`, `pl` (1 × e2-medium Spot VM each, label `region=AT/NO/PL`) in `europe-north1-a` |
| `kustomization.yaml` | the manifests of `k8s/` with the GKE changes (see below) |
| `deploy.sh` | Strimzi, `db-init`, the manifests, monitoring, waits until everything runs |
| `delete-cluster.sh` | deletes the cluster and its disks after the demo |

## What is different from kind

| | kind (laptop) | GKE |
| --- | --- | --- |
| Regions AT / NO / PL | labels on 3 kind workers | 3 node pools with the label `region` |
| Kafka | 1 broker, replication factor 1 | **3 brokers, replication factor 3, `min.insync.replicas` 2** (ADR 0001): one broker can fail without losing a night |
| Images | `<service>:dev`, loaded with `kind load` | `ghcr.io/barbaraklimektomatova/apnea-<service>` (ADR 0014, pushed by `cd.yml`) |
| LLM summary | Ollama on the laptop | off (`USE_LLM=0`): no GPU or Ollama in the cluster, the result is saved without the summary (ADR 0009) |
| Metrics for the HPA | metrics-server installed by `k8s/apps.sh` | built into GKE |
| Dashboard, Grafana | `kubectl port-forward` | the same: nothing is public, the dashboard shows health data and has no login |

## Steps

**0. Once:** a Google Cloud project with billing, the gcloud CLI, and a budget alert (Billing → Budgets, e.g. 20 €).

```bash
brew install --cask google-cloud-sdk
```
```bash
gcloud auth login
```
```bash
gcloud components install gke-gcloud-auth-plugin
```

**1. Images on ghcr.io.** `cd.yml` pushes them on every push to `main`. The packages are private at first:
either make the 8 `apnea-*` packages public (GitHub → Packages → Package settings → Change visibility), or
give `deploy.sh` a token with `read:packages` (`GHCR_USER`, `GHCR_TOKEN`).

**2. Cluster** (about 10 minutes):

```bash
PROJECT=<project-id> bash k8s/gke/create-cluster.sh
```

**3. System** (about 10 minutes, Kafka with 3 brokers takes the longest):

```bash
NIGHTS=1 bash k8s/gke/deploy.sh
```

**4. Check:**

```bash
kubectl get nodes -L region
```
```bash
kubectl get pods -o wide
```
```bash
kubectl port-forward svc/doctor-dashboard 8501:8501
```

**5. Delete after the demo** (the cluster costs money every hour):

```bash
PROJECT=<project-id> bash k8s/gke/delete-cluster.sh
```

## Automatic deployment from GitHub (optional)

`cd.yml` deploys only if the secret `KUBE_CONFIG` exists in the GitHub environment `production`.
The GitHub runner has no gcloud, so the kubeconfig uses the token of a Kubernetes ServiceAccount:

```bash
kubectl create serviceaccount github-deployer
```
```bash
kubectl create clusterrolebinding github-deployer --clusterrole=cluster-admin --serviceaccount=default:github-deployer
```
```bash
kubectl create token github-deployer --duration=168h
```

Put the token and the cluster address (`kubectl config view --minify`) into a kubeconfig and save it as the secret
`KUBE_CONFIG`. The token is valid for 7 days, enough for the course; without the secret `cd.yml` only builds and pushes.

## Cost (estimate, europe-north1)

3 × e2-standard-2 + 3 × e2-medium Spot + disks ≈ 0.25 € per hour, about 6 € per day. Run it only for the demo and delete it.

## Limits

- The database passwords are the local development ones from `k8s/apnea-config.yaml` and `k8s/base/postgres.yaml`;
  for real patients they would come from Secret Manager.
- One zone, one cluster: the regions AT / NO / PL are simulated with node pools (ADR 0004), not real data centres.
