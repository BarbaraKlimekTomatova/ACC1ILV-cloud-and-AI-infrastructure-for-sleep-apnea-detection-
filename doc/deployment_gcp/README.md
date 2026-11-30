# Deployment on Google Cloud (GCP)

This guide explains how we deploy the sleep-apnea detection platform on Google Cloud.

**Approach:** one Compute Engine VM running a local Kubernetes cluster (**kind**), using
the project's existing scripts in `k8s/`. The AT / NO / PL nodes of the carbon-aware
scheduler are simulated as kind nodes on that single VM.

Why this setup?
- See [ADR 0015](../../ADR/0015-gcp-deployment-on-one-vm-with-kind.md) for the options we compared (GKE Standard, GKE Autopilot, Cloud Run, one VM).
- Region europe-north1 (Finland): 98 % carbon-free energy and 39 gCO₂eq/kWh vs 40 % and 643 gCO₂eq/kWh in Warsaw (Google 2024 data), consistent with our carbon-aware design (see ../co2-tradeoffs.md).
- One VM = one predictable price, and almost €0 when it is stopped.
- The repo is already built for kind, so the scripts run unchanged. A GKE cluster (doc/gcp-architecture.md) would need more setup and cost more.

| Item | Value |
|---|---|
| Project ID | `sleep-apnea-516311` (display name: `sleep-apnea`) |
| Region / zone | `europe-north1` (Finland) / `europe-north1-a` |
| VM | `apnea-vm`, `e2-standard-4` (4 vCPU, 16 GB), Spot, Ubuntu 24.04, 40 GB disk |

**Where to run each command:** check the prompt first.

| Prompt starts with | You are on | Run there |
|---|---|---|
| `...@cloudshell:~ (sleep-apnea-516311)$` | Cloud Shell | `gcloud ...` (create / delete / stop / start / ssh the VM) |
| `...@apnea-vm:~$` | the VM | `kind`, `kubectl`, `docker`, `bash k8s/...`, `k9s` |
| `PS C:\Users\...` | your Windows laptop | Headlamp, and `gcloud` only if the Cloud SDK is installed |

---

## 1. Project and billing setup (one time)

All commands in this section run in **Cloud Shell** (the `>_` icon in the Google Cloud console).

**1.1 Select the project.** Use the **project ID**, not the display name. Project IDs are
globally unique, so the ID usually has a number suffix.
```bash
gcloud projects list                       # look at the PROJECT_ID column
gcloud config set project sleep-apnea-516311
```
The Cloud Shell prompt should now end with `(sleep-apnea-516311)$`.

**1.2 Link a billing account to the project**
```bash
gcloud billing accounts list               # pick an account with OPEN = True
gcloud billing projects link sleep-apnea-516311 --billing-account=<BILLING_ACCOUNT_ID>
```

**1.3 Enable Compute Engine**
```bash
gcloud services enable compute.googleapis.com
```

## 2. Cost protection (one time, before creating anything)

Our billing account is a **paid account** (not a free trial), so usage is charged.
GCP has **no automatic spending cap** for Compute Engine, so we use three safeguards.

**2.1 Budget with email alerts (€20)**
```bash
gcloud services enable billingbudgets.googleapis.com
gcloud billing budgets create --billing-account=<BILLING_ACCOUNT_ID> \
  --display-name="sleep-apnea-budget" --budget-amount=20EUR \
  --filter-projects=projects/sleep-apnea-516311 \
  --threshold-rule=percent=0.25 --threshold-rule=percent=0.5 \
  --threshold-rule=percent=0.9 --threshold-rule=percent=1.0
```
A budget only **sends emails**. It does not stop anything.

**2.2 CPU quota = 4.** This is a hard limit on resources.

In the console, go to **IAM & Admin → Quotas & System Limits**. Make sure the project
selector shows **sleep-apnea** (not the organization). Then:
- Filter on **Metric: `compute.googleapis.com/cpus`** and region **europe-north1**.
  Avoid `a2_cpus`, `n2_cpus` and other variants.
- Tick **only that one line**, click **Edit**, and set the value to **4**.
- Recommended: also set **CPUs (all regions)** to 4.

Same thing from Cloud Shell. `--billing-project` is required, otherwise Cloud Shell uses
Google's default project and fails:
```bash
gcloud services enable cloudquotas.googleapis.com
gcloud beta quotas preferences create \
  --service=compute.googleapis.com --quota-id=CPUS-per-project-region \
  --dimensions=region=europe-north1 --preferred-value=4 \
  --preference-id=cpu-limit-north1 \
  --project=sleep-apnea-516311 --billing-project=sleep-apnea-516311
```
If you get "Quota Preference ... already exist", check the current value in the console
(it was already 4 in our case).

GCP now refuses to create anything bigger than one 4-vCPU VM.

**2.3 Stop the VM after each session** (see section 7).

## 3. Create the VM

In **Cloud Shell**:
```bash
gcloud compute instances create apnea-vm \
  --zone=europe-north1-a --machine-type=e2-standard-4 \
  --provisioning-model=SPOT --instance-termination-action=STOP \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --boot-disk-size=40GB
```
A **Spot VM** costs much less but can be interrupted by Google. For demo day, create or
recreate the VM **without** `--provisioning-model=SPOT --instance-termination-action=STOP`.

Connect to the VM:
```bash
gcloud compute ssh apnea-vm --zone=europe-north1-a
```
The first time, gcloud creates an SSH key: answer `Y` and press Enter for an empty
passphrase. **Don't press Ctrl+C** during "Updating project ssh metadata…", which can take
up to a minute. Once you're connected, the prompt shows `@apnea-vm`.

## 4. Install the tools on the VM (one time)

On the **VM**:
```bash
# Docker
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER

# kubectl and helm
sudo snap install kubectl --classic
curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash

# kind
curl -Lo kind https://github.com/kubernetes-sigs/kind/releases/latest/download/kind-linux-amd64
chmod +x kind && sudo mv kind /usr/local/bin/

exit    # log out once so Docker works without sudo, then reconnect
```
Then reconnect from Cloud Shell:
```bash
gcloud compute ssh apnea-vm --zone=europe-north1-a
```

## 5. Deploy the application

On the **VM**:

**5.1 Get the code**
```bash
git clone <REPO_URL>
cd ACC1ILV-cloud-and-AI-infrastructure-for-sleep-apnea-detection-
```
For a private repo, use a GitHub **personal access token** as the password.

**5.2 Run the project scripts in order**, one at a time, waiting for each to finish:
```bash
kind create cluster --config k8s/kind/cluster.yaml   # cluster with the AT/NO/PL nodes
bash k8s/base/install.sh                             # Kafka + PostgreSQL + topics
bash k8s/apps.sh                                     # builds images (:dev) and deploys the services
bash k8s/e2e.sh                                      # sends the 5 demo nights and checks results
bash k8s/monitoring/install.sh                       # Prometheus, Grafana, Kafka exporter
```

**5.3 Check**
```bash
kubectl get nodes --show-labels
kubectl get pods -A -o wide          # -o wide shows which node (AT/NO/PL) each pod runs on
```

## 6. Open the dashboard and Grafana

The application runs inside the VM, so it isn't visible in the GCP console. We reach it
through an SSH tunnel and Cloud Shell **Web Preview**. No public IP or load balancer is
needed, which keeps it cheaper and safer.

**6.1** On the VM, find the service names and ports:
```bash
kubectl get svc -A | grep -Ei "dashboard|grafana|prometheus"
```

**6.2** In a **new Cloud Shell tab** (the `+` button), open the tunnel:
```bash
gcloud compute ssh apnea-vm --zone=europe-north1-a -- -L 8080:localhost:8080 -L 3000:localhost:3000
```

**6.3** In that VM session, forward the services. Replace the placeholders with the values from 6.1:
```bash
kubectl port-forward -n <NAMESPACE> svc/doctor-dashboard 8080:<PORT> &
kubectl port-forward -n <GRAFANA_NAMESPACE> svc/<GRAFANA_SERVICE> 3000:<PORT> &
```

**6.4** In Cloud Shell, click **Web Preview**:
- **Preview on port 8080** opens the doctor dashboard.
- **Change port → 3000** opens Grafana (user `admin`; the password is in the monitoring install output).

Keep that tab open: closing it closes the tunnel.

**Also visible in the GCP console**
- VM CPU, memory and disk: **Compute Engine → VM instances → apnea-vm → Observability**
- Costs: **Billing → Reports**, filtered on project `sleep-apnea` (data has a few hours of delay)

### Graphical view of the cluster (optional)

**k9s on the VM** (terminal UI, nothing to install on the laptop). On the VM:
```bash
curl -L https://github.com/derailed/k9s/releases/latest/download/k9s_Linux_amd64.tar.gz | tar xz k9s
sudo mv k9s /usr/local/bin/
k9s --context kind-apnea          # type :nodes or :pods, q to quit
```

**Headlamp on the Windows laptop**, connected to the VM through an SSH tunnel.

1. On the laptop (PowerShell), one time only:
   ```powershell
   winget install headlamp
   winget install Google.CloudSDK     # then reopen PowerShell
   gcloud init                        # log in, choose project sleep-apnea-516311
   ```
2. On the VM, export the cluster config and note the port:
   ```bash
   kubectl config view --minify --flatten > ~/kind-apnea.yaml
   grep server ~/kind-apnea.yaml      # e.g. https://127.0.0.1:39421
   ```
3. On the laptop (PowerShell), copy the file and open the tunnel, using the same port.
   Keep this window open:
   ```powershell
   gcloud compute scp apnea-vm:~/kind-apnea.yaml . --zone=europe-north1-a
   gcloud compute ssh apnea-vm --zone=europe-north1-a -- -N -L 39421:127.0.0.1:39421
   ```
4. In Headlamp, go to **Add cluster → Load from kubeconfig**, select `kind-apnea.yaml`,
   and open **kind-apnea**. Useful views: **Nodes** (labels AT / NO / PL),
   **Workloads → Pods** (Node column) and **Map**.

The port changes every time the kind cluster is recreated, so redo steps 2 and 3 after that.

## 7. Stop and start (every session)

In **Cloud Shell**:
```bash
# end of the work session — ALWAYS do this
gcloud compute instances stop apnea-vm --zone=europe-north1-a

# next session
gcloud compute instances start apnea-vm --zone=europe-north1-a
gcloud compute ssh apnea-vm --zone=europe-north1-a
```
After a restart, check the cluster with `kubectl get pods -A`. If the kind node containers
didn't come back up, start them with `docker start $(docker ps -aq)`, or recreate the
cluster (section 5.2).

**Optional: automatic stop every evening at 20:00**, as a safety net in case you forget:
```bash
gcloud projects add-iam-policy-binding sleep-apnea-516311 \
  --member="serviceAccount:service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com" \
  --role="roles/compute.instanceAdmin.v1" --condition=None
gcloud compute resource-policies create instance-schedule stop-nightly \
  --region=europe-north1 --vm-stop-schedule="0 20 * * *" --timezone=Europe/Vienna
gcloud compute instances add-resource-policies apnea-vm \
  --resource-policies=stop-nightly --zone=europe-north1-a
```
`<PROJECT_NUMBER>` is shown by `gcloud projects list`.

## 8. Estimated costs

These are approximate figures. The exact hourly price is shown in the console when you create the VM.

| Scenario | Approx. per month |
|---|---|
| VM stopped (disk only) | $2–5 |
| ~4 h/day on weekdays, stopped otherwise | $8–12 |
| One demo day on a normal (non-Spot) VM | ~$1.50 extra |
| ⚠️ Spot VM forgotten 24/7 | $45–55 (above the €20 budget) |

The main risk is **forgetting to stop the VM**.

## 9. Delete everything at the end of the project

In **Cloud Shell**:
```bash
gcloud compute instances delete apnea-vm --zone=europe-north1-a
gcloud compute resource-policies delete stop-nightly --region=europe-north1   # if created
gcloud compute disks list              # should be empty
gcloud compute addresses list          # should be empty
```

## Troubleshooting (errors we hit)

| Error | Cause | Fix |
|---|---|---|
| `does not have permission to access projects instance [...]` | Wrong project ID (display name used, or a typo) | `gcloud projects list`, then use the PROJECT_ID |
| `Billing account for project ... is not found` | No billing account linked | Section 1.2 |
| `Updating project ssh metadata...aborted by ctrl-c` | SSH setup interrupted | Run `gcloud compute ssh` again and wait |
| VM first created in Warsaw | Wrong region for a carbon-aware project | Deleted it and recreated it in europe-north1 (set CPU quota = 4 there first) |
| `path "./apnea-detector" not found` | Command run outside the repo / wrong path | `cd` into the repo; services live in `services/` |
| Quota page shows no Compute Engine lines | Organization selected instead of the project, or API not enabled | Select **sleep-apnea** in the top bar; enable `compute.googleapis.com` |
| `Request had insufficient authentication scopes` (on VM delete) | `gcloud compute instances delete` run **on the VM** | `exit`, then run it in Cloud Shell |
| `cloudquotas.googleapis.com API requires a quota project` | Cloud Shell uses Google's default project | Add `--billing-project=sleep-apnea-516311` |
| `sudo` / `k9s` not recognized | Linux commands run in Windows PowerShell | SSH into the VM first (`@apnea-vm` prompt) |
| `permission denied ... docker.sock` | Docker group not active yet | `exit` and reconnect via SSH |
