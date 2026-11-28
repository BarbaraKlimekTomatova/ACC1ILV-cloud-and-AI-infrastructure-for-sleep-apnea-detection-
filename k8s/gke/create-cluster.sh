#!/usr/bin/env bash
# Creates the GKE cluster for the demo (Owner: Barbara). Costs money while it runs: delete it after
# the demo with k8s/gke/delete-cluster.sh. Needs the gcloud CLI, a project with billing and:
#   gcloud auth login
#   PROJECT=<your-project-id> bash k8s/gke/create-cluster.sh
#
# One zonal GKE Standard cluster in europe-north1 (Finland, ~98 % carbon-free energy):
#   pool "system": 3 x e2-standard-2 (Kafka 3 brokers, PostgreSQL, the other services, monitoring)
#   pools "at", "no", "pl": 1 x e2-medium Spot VM each, label region=AT/NO/PL (simulated regions,
#   the carbon-scheduler moves the apnea-detector there, ADR 0004)
set -euo pipefail

PROJECT="${PROJECT:?set PROJECT to your Google Cloud project id}"
ZONE="${ZONE:-europe-north1-a}"
CLUSTER="${CLUSTER:-apnea}"

step() { printf '\n== %s\n' "$*"; }

gcloud config set project "$PROJECT"

step "enable the GKE API"
gcloud services enable container.googleapis.com

step "cluster $CLUSTER in $ZONE (pool system)"
gcloud container clusters create "$CLUSTER" \
  --zone "$ZONE" \
  --release-channel regular \
  --num-nodes 3 \
  --machine-type e2-standard-2 \
  --disk-size 30 \
  --node-pool-name system \
  --no-enable-basic-auth

for r in AT NO PL; do
  pool=$(echo "$r" | tr '[:upper:]' '[:lower:]')
  step "node pool $pool (region=$r)"
  gcloud container node-pools create "$pool" \
    --cluster "$CLUSTER" --zone "$ZONE" \
    --machine-type e2-medium --disk-size 30 --spot \
    --num-nodes 1 --enable-autoscaling --min-nodes 0 --max-nodes 1 \
    --node-labels "region=$r"
done

step "kubectl credentials"
gcloud container clusters get-credentials "$CLUSTER" --zone "$ZONE"
kubectl get nodes -L region

echo "Next: bash k8s/gke/deploy.sh"
