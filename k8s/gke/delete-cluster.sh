#!/usr/bin/env bash
# Deletes the GKE cluster and its disks (Owner: Barbara). Everything can be created again from
# the manifests (k8s/gke/create-cluster.sh + deploy.sh).
#   PROJECT=<your-project-id> bash k8s/gke/delete-cluster.sh
set -euo pipefail
PROJECT="${PROJECT:?set PROJECT to your Google Cloud project id}"
ZONE="${ZONE:-europe-north1-a}"
CLUSTER="${CLUSTER:-apnea}"
gcloud container clusters delete "$CLUSTER" --zone "$ZONE" --project "$PROJECT" --quiet
echo "Check that no disks are left: gcloud compute disks list --project $PROJECT"
