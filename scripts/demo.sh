#!/usr/bin/env bash
# Demo switches for the kind cluster (UC5, UC7). Owner: Barbara.
# Changes only the settings of the carbon-scheduler (env) or starts a training Job; the cluster then
# reacts by itself (ADR 0003, 0004, 0005). See the effect in Headlamp, Grafana, Prometheus and the
# folded "For the team: model & carbon" part of the doctor-dashboard.
#
#   bash scripts/demo.sh night     simulated 23:00 without NO: AT runs on gas (~360 gCO2/kWh > 300)
#                                  -> high carbon: detector moves to AT, HPA max 1 pod, analysis pauses
#   bash scripts/demo.sh day       simulated 13:00 without NO: AT has sun (~120) -> low carbon, max 3 pods
#   bash scripts/demo.sh fastday   a whole simulated day in ~2.5 min (1 s = 10 min), starts at 18:00
#   bash scripts/demo.sh train     start a training Job from the CronJob model-trainer now
#   bash scripts/demo.sh status    carbon mode, detector pods and nodes, newest decisions and Jobs
#   bash scripts/demo.sh reset     back to the settings of k8s/carbon-scheduler.yaml
set -euo pipefail
cd "$(dirname "$0")/.."                          # repo root

D=deployment/carbon-scheduler

status() {
  echo "== detector HPA (MAXPODS = carbon limit)"
  kubectl get hpa apnea-detector
  echo "== detector pods and their nodes (region)"
  kubectl get pods -l app=apnea-detector -o wide
  kubectl get nodes -L region --no-headers | awk '{print "   " $1 "  region=" $NF}'
  echo "== newest decisions of the carbon-scheduler"
  kubectl exec postgres-0 -- psql -U postgres -d sleep_apnea -c \
    "select to_char(at, 'HH24:MI') as at, action, region, round(carbon_intensity) as gco2_kwh, reason
     from carbon_decisions order by id desc limit 6"
  echo "== training Jobs"
  kubectl get jobs -l app=model-trainer 2>/dev/null || true
}

switch() {   # REGIONS SPEED START_TIME
  kubectl set env "$D" REGIONS="$1" SPEED="$2" START_TIME="$3" FORCE_MODE-
  kubectl rollout status "$D" --timeout=2m
  echo "waiting 20 s for the first decisions ..."
  sleep 20
  status
}

case "${1:-}" in
  night)   switch AT,PL 1 23:00 ;;
  day)     switch AT,PL 1 13:00 ;;
  fastday) switch AT,PL 600 18:00 ;;
  train)
    job="model-trainer-demo-$(date +%H%M%S)"
    kubectl create job --from=cronjob/model-trainer "$job"
    echo "follow it: kubectl logs job/$job -f"
    ;;
  status)  status ;;
  reset)
    kubectl apply -f k8s/carbon-scheduler.yaml
    kubectl rollout status "$D" --timeout=2m
    ;;
  *)
    sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
    ;;
esac
