# ADR 0015: GCP deployment on one Compute Engine VM with kind (europe-north1)

## Status

Accepted. For the course deployment and demo, this replaces the GKE setup in
[doc/gcp-architecture.md](../doc/gcp-architecture.md), which stays the target architecture for a real operation.

## Context
The system has to run on a public cloud for the demo. The draft in doc/gcp-architecture.md plans a GKE Standard
cluster with node pools AT / NO / PL, 3 Kafka brokers, Artifact Registry and a load balancer. For a course
project with 5 simulated patients, this is more setup work and more money than we need. Our billing account is a
paid account (no free trial), and GCP has no automatic spending cap for Compute Engine or GKE.

The repository already runs completely on **kind** (`k8s/kind/cluster.yaml`, `k8s/base/install.sh`,
`k8s/apps.sh`, `k8s/e2e.sh`, `k8s/monitoring/install.sh`).

## Options
1. **GKE Standard** (doc/gcp-architecture.md): real nodes per simulated region, managed control plane, close to
   production. But several items are billed separately (nodes, disks, load balancer, Artifact Registry), the
   manifests need registry and storage changes, and the cost is harder to predict.
2. **GKE Autopilot:** less to manage, but we cannot create our own node pools with labels AT / NO / PL, which
   ADR 0004 needs.
3. **Cloud Run:** cheapest and simplest, but stateless HTTP containers only. Kafka, the long-running consumers,
   the ZeroMQ alert path (ADR 0002) and moving the detector between regions (ADR 0004) do not fit.
4. **One Compute Engine VM running kind:** the same cluster as on our laptops, so the scripts run unchanged.
   One machine means one predictable price, and it costs almost nothing when stopped.

## Decision
We use option 4.

| Item | Choice |
| --- | --- |
| VM | `apnea-vm`, `e2-standard-4` (4 vCPU, 16 GB), Spot, Ubuntu 24.04, 40 GB disk |
| Region | **europe-north1 (Finland)**, zone `europe-north1-a` |
| Cluster | kind, created with `k8s/kind/cluster.yaml` (simulated regions AT / NO / PL as node labels, ADR 0004) |
| Images | built on the VM by `k8s/apps.sh` (`<service>:dev`), loaded into kind |
| Access | SSH tunnel + Cloud Shell Web Preview (no public IP for the services, no load balancer) |
| Cost control | budget with email alerts (€20), CPU quota = 4 in the region, VM stopped after each session |

**Region:** europe-north1 has 98 % carbon-free energy and 39 gCO₂eq/kWh, against 40 % and 643 gCO₂eq/kWh in
europe-central2 (Warsaw) (Google data, 2024). The first VM was created in Warsaw by mistake, then deleted and
recreated in Finland, so that the deployment matches our carbon-aware design (ADR 0003, ADR 0010).

The step-by-step procedure is in [doc/deployment_gcp/README.md](../doc/deployment_gcp/README.md).

## Consequences
- **Same behaviour as locally:** carbon-signal, time-shifting, model switching and moving the detector between
  AT / NO / PL work as on kind (ADR 0003, ADR 0004).
- **No real separation of regions or machines:** all nodes are containers on one VM. If the VM stops, the whole
  system stops. This is acceptable for a demo without real patients, not for production.
- **Kafka has 1 broker, not 3** (ADR 0001, ADR 0012): the nights survive a pod or broker restart (persistent
  volume), but not the loss of the VM disk. The 3-broker setup stays in the GKE target architecture.
- **Spot VM:** Google can stop it at any time. For the demo we recreate it without Spot.
- **Continuous deployment** (ADR 0014) still builds and pushes the images to ghcr.io, but the deploy step does
  not reach this cluster: kind's API server only listens on the VM's localhost, and we do not set `KUBE_CONFIG`.
  We deploy on the VM with `k8s/apps.sh`.
- **No GCP-managed view of the cluster:** pods are not visible in the GCP console. We use kubectl, k9s, Headlamp
  (through an SSH tunnel) and Grafana.
- **Cost:** roughly $2–5 per month when stopped (disk) and $8–12 per month with a few hours of use per working
  day. The main risk is forgetting to stop the VM; a Spot VM running 24/7 would cost about $45–55 per month.
- **Sustainability trade-off:** one VM instead of a GKE cluster with 4 node pools and 3 brokers uses much less
  memory, energy and money. In the cleanest available European region, the CO₂ of the VM is small (about 0.1 kg
  per month at our usage, against about 1.5 kg in Warsaw). The price is no high availability.
