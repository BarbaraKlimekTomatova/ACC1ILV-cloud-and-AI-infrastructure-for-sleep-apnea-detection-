#!/usr/bin/env bash
# Live view of the carbon-aware behaviour of the apnea-detector (demo video, segments 3-6).
# Refreshes every few seconds and shows what the carbon-scheduler changes:
#   target region (node affinity), autoscaler limit, detector pods + their region,
#   paused / resumed, Kafka lag (nights waiting) and the newest carbon decisions.
#
#   bash scripts/watch.sh             refresh every 3 s, Ctrl+C to stop
#   INTERVAL=5 bash scripts/watch.sh  slower refresh
#   LAG=0 bash scripts/watch.sh       without the Kafka lag (faster)
INTERVAL="${INTERVAL:-3}"
LAG="${LAG:-1}"

lag_of() {   # total lag of a consumer group (sum of the LAG column)
  kubectl exec apnea-dual-role-0 -- /opt/kafka/bin/kafka-consumer-groups.sh \
    --bootstrap-server localhost:9092 --describe --group "$1" 2>/dev/null |
    awk '$6 ~ /^[0-9]+$/ {s += $6} END {print s + 0}'
}

while true; do
  # node -> region, e.g. apnea-worker -> AT
  declare -A REGION=()
  while read -r node region; do REGION[$node]=$region; done < <(
    kubectl get nodes -o custom-columns=N:.metadata.name,R:.metadata.labels.region --no-headers)

  target=$(kubectl get deploy apnea-detector -o jsonpath='{.spec.template.spec.affinity.nodeAffinity.preferredDuringSchedulingIgnoredDuringExecution[0].preference.matchExpressions[0].values[0]}')
  hpa=$(kubectl get hpa apnea-detector --no-headers -o custom-columns=MIN:.spec.minReplicas,MAX:.spec.maxReplicas,NOW:.status.currentReplicas)
  pods=$(kubectl get pods -l app=apnea-detector --no-headers \
    -o custom-columns=POD:.metadata.name,PHASE:.status.phase,NODE:.spec.nodeName,DEL:.metadata.deletionTimestamp)
  state=$(kubectl logs deployment/apnea-detector --tail=200 2>/dev/null | grep -Eo "analysis (paused|resumed)[^\"]*" | tail -1)
  if [ "$LAG" = "1" ]; then lag_det=$(lag_of apnea-detector); lag_alert=$(lag_of alert-check); fi
  decisions=$(kubectl exec postgres-0 -- psql -U postgres -d sleep_apnea -c \
    "select to_char(at, 'HH24:MI') as at, action, region, round(carbon_intensity) as gco2_kwh, reason
     from carbon_decisions order by id desc limit 5" 2>/dev/null)

  clear
  echo "=================  apnea-detector, carbon-aware view  ($(date +%H:%M:%S))  ================="
  echo
  printf "  Target region (set by carbon-scheduler) : %s\n" "${target:-?}"
  read -r min max now <<< "$hpa"
  printf "  Autoscaler                              : min %s   MAX %s   running %s\n" "$min" "$max" "$now"
  printf "  Analysis                                : %s\n" "${state:-running (no pause yet)}"
  if [ "$LAG" = "1" ]; then
    printf "  Kafka lag  apnea-detector (nights wait) : %s minutes\n" "$lag_det"
    printf "  Kafka lag  alert-check (never waits)    : %s minutes\n" "$lag_alert"
  fi
  echo
  echo "  Detector pods:"
  printf "    %-38s %-12s %-16s %s\n" POD STATUS NODE REGION
  while read -r pod phase node del; do
    [ -z "$pod" ] && continue
    status=$phase; [ "$del" != "<none>" ] && status=Terminating
    printf "    %-38s %-12s %-16s %s\n" "$pod" "$status" "$node" "${REGION[$node]:--}"
  done <<< "$pods"
  echo
  echo "  Newest carbon decisions:"
  echo "$decisions" | sed 's/^/    /'
  unset REGION
  sleep "$INTERVAL"
done
