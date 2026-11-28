#!/usr/bin/env bash
# Monitoring on the cluster (UC6): Prometheus, Grafana ("System health", "AI & carbon"), Kafka exporter.
# Owner: Aliénor. Run after the base and the services:
#
#   bash k8s/base/install.sh && bash k8s/apps.sh && bash k8s/monitoring/install.sh
#   kubectl port-forward svc/grafana 3000:3000        -> http://localhost:3000
#   kubectl port-forward svc/prometheus 9090:9090     -> http://localhost:9090/alerts
#
# The config files stay in monitoring/ (the same files as docker compose); this script puts them
# into ConfigMaps. Safe to run again: changed files -> new checksum -> new pods.
set -euo pipefail

cd "$(dirname "$0")/../.."                       # repo root
WAIT="${WAIT:-5m}"
step() { printf '\n== %s\n' "$*"; }
cm() {  # name, --from-file args...
  local name=$1; shift
  kubectl create configmap "$name" "$@" --dry-run=client -o yaml | kubectl apply -f -
}

step "ConfigMaps from monitoring/"
cm prometheus-config --from-file=prometheus.yml=monitoring/prometheus/prometheus-k8s.yml
cm prometheus-rules --from-file=monitoring/prometheus/rules/
cm grafana-datasources --from-file=monitoring/grafana/provisioning/datasources/
cm grafana-providers --from-file=monitoring/grafana/provisioning/dashboards/
cm grafana-dashboards --from-file=monitoring/grafana/dashboards/

step "Prometheus, Grafana, Kafka exporter"
kubectl apply -f k8s/monitoring/
sum() { cat "$@" | sha256sum | cut -c1-16; }
kubectl patch deployment prometheus --type=merge -p \
  "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"checksum/config\":\"$(sum monitoring/prometheus/prometheus-k8s.yml monitoring/prometheus/rules/*.yml)\"}}}}}"
kubectl patch deployment grafana --type=merge -p \
  "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"checksum/config\":\"$(sum monitoring/grafana/provisioning/*/*.yml monitoring/grafana/dashboards/*.json)\"}}}}}"
for d in prometheus grafana kafka-exporter; do
  kubectl rollout status "deployment/$d" --timeout="$WAIT"
done

step "done"
kubectl get pods -l 'app in (prometheus, grafana, kafka-exporter)' -o wide
cat <<MSG

Grafana:    kubectl port-forward svc/grafana 3000:3000      -> http://localhost:3000  (dashboard "System health")
Prometheus: kubectl port-forward svc/prometheus 9090:9090   -> http://localhost:9090/targets
MSG
