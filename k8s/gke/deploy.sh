#!/usr/bin/env bash
# Deploys the whole system to the GKE cluster (Owner: Barbara). Run after create-cluster.sh,
# with kubectl pointing at GKE. The images must already be on ghcr.io (cd.yml pushes them).
#   bash k8s/gke/deploy.sh
# Settings:
#   GHCR_USER, GHCR_TOKEN   only if the ghcr.io packages are private (token with read:packages)
#   TAG=latest              image tag, e.g. sha-<commit> from cd.yml
#   NIGHTS=1                also start the device-simulator Job (5 demo nights)
set -euo pipefail

cd "$(dirname "$0")/../.."                       # repo root
WAIT="${WAIT:-10m}"
TAG="${TAG:-latest}"
REG="ghcr.io/barbaraklimektomatova"

step() { printf '\n== %s\n' "$*"; }

step "nodes and regions (labels come from the node pools)"
kubectl get nodes -L region

if [ -n "${GHCR_TOKEN:-}" ]; then
  step "pull secret for the private ghcr.io packages"
  kubectl create secret docker-registry ghcr --docker-server=ghcr.io \
    --docker-username="${GHCR_USER:?set GHCR_USER}" --docker-password="$GHCR_TOKEN" \
    --dry-run=client -o yaml | kubectl apply -f -
fi

step "Strimzi operator"
kubectl apply --server-side --force-conflicts -f "https://strimzi.io/install/latest?namespace=default"
kubectl rollout status deployment/strimzi-cluster-operator --timeout="$WAIT"

step "db-init ConfigMap (db/init/)"
kubectl create configmap db-init --from-file=db/init/ --dry-run=client -o yaml | kubectl apply -f -

step "manifests (k8s/gke = k8s/ with the GKE changes)"
kubectl kustomize --load-restrictor LoadRestrictionsNone k8s/gke | kubectl apply -f -

if [ -n "${GHCR_TOKEN:-}" ]; then
  for sa in default carbon-scheduler; do
    kubectl patch serviceaccount "$sa" -p '{"imagePullSecrets":[{"name":"ghcr"}]}'
  done
fi

if [ "$TAG" != "latest" ]; then
  step "image tag $TAG"
  for d in apnea-detector ahi-triage alert-check alert-service carbon-scheduler doctor-dashboard; do
    kubectl set image "deployment/$d" "$d=$REG/apnea-$d:$TAG"
  done
  kubectl set image cronjob/model-trainer "model-trainer=$REG/apnea-model-trainer:$TAG"
fi

step "wait for Kafka (3 brokers) and PostgreSQL"
kubectl wait kafka/apnea --for=condition=Ready --timeout="$WAIT"
kubectl wait kafkatopic --all --for=condition=Ready --timeout="$WAIT"
kubectl rollout status statefulset/postgres --timeout="$WAIT"

step "monitoring (Prometheus, Grafana, Kafka exporter)"
bash k8s/monitoring/install.sh

step "services"
for d in apnea-detector ahi-triage alert-check alert-service carbon-scheduler doctor-dashboard; do
  kubectl rollout status "deployment/$d" --timeout="$WAIT"
done

if [ "${NIGHTS:-0}" = "1" ]; then
  step "device-simulator Job (5 demo nights)"
  kubectl delete job device-simulator --ignore-not-found
  sed "s#image: device-simulator:dev#image: $REG/apnea-device-simulator:$TAG#" k8s/jobs/device-simulator.yaml \
    | kubectl apply -f -
fi

step "done"
kubectl get pods -o wide
cat <<MSG
Dashboard: kubectl port-forward svc/doctor-dashboard 8501:8501  -> http://localhost:8501
Grafana:   kubectl port-forward svc/grafana 3000:3000           -> http://localhost:3000
Nothing is public on purpose: the dashboard shows health data and has no login.
MSG
