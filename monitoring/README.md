# Monitoring (UC6)

Prometheus reads `/metrics` of the services every 15 s, Grafana shows the dashboards, the alert rules warn the team
([UC6](../diagrams/sequences/22.11_B_UC6-monitor-system-and-footprint_v1.md), [ADR 0006](../ADR/0006-monitoring-system-and-ai-behaviour.md)).

```
monitoring/
  prometheus/rules/ai-and-carbon.yml        recording rules + UC6 A1 alerts (Barbara)
  prometheus/tests/ai-and-carbon.test.yml   promtool unit tests of the rules
  prometheus/rules/system-health.yml        recording rules + UC6 A2 alerts + CO2 / F1 trade-off (Aliénor)
  prometheus/tests/system-health.test.yml   promtool unit tests of these rules
  prometheus/prometheus.yml                 scrape config for docker compose (job = service name)
  prometheus/prometheus-k8s.yml             scrape config for Kubernetes (pods with prometheus.io/scrape, job = label app)
  grafana/dashboards/ai-and-carbon.json     dashboard "AI & carbon" (Barbara)
  grafana/dashboards/system-health.json     dashboard "System health" (Aliénor), Grafana home page
  grafana/provisioning/                     data source "Prometheus" + dashboard provider (Aliénor)
```

## Run it

| Where | How | Open |
|---|---|---|
| docker compose | `docker compose --profile detector --profile triage --profile sim --profile monitoring up --build -d` | Grafana http://localhost:3000 (admin / admin), Prometheus http://localhost:9090/alerts |
| Kubernetes | `bash k8s/monitoring/install.sh` (after `k8s/apps.sh`) | `kubectl port-forward svc/grafana 3000:3000` |

Both use the same files from this folder: same job names, same rules, same dashboards.

## Dashboard "System health"

| Row | Panels | Metrics |
| --- | --- | --- |
| Services | up per service, pods per service, detector max pods set by the carbon-scheduler | `up`, `carbon_detector_max_pods` |
| Kafka | consumer lag per group (nights waiting), messages into `raw-signals`, detector paused | `kafka_consumergroup_lag_sum` (Kafka exporter), `simulator_messages_sent_total`, `detector_paused` |
| Urgent alerts (UC3) | alert latency p95 / median with the 5 s line, alerts stored / grouped / dropped | `alert_service_latency_seconds`, `alert_service_*_total`, `alert_check_alerts_total` |
| Night pipeline | minutes per stage, nights in progress / finished, deadline 08:00 missed | `simulator_*`, `alert_check_minutes_total`, `detector_minutes_total`, `triage_*` |
| Carbon decisions (UC5) | intensity per region, pause / resume / move / scale per hour, carbon mode | `carbon_intensity`, `carbon_decisions_total`, `carbon_high_mode` |
| Trade-off | **CO₂ saved by the fast rule against the F1 we pay for it** | `carbon:gco2_saved_by_fast:1h`, `detector:f1_expected:1h`, `detector:fast_share:1h` |

The trade-off panels use two constants measured by `scripts/compare_models.py` (doc/co2-tradeoffs.md):
the accurate model needs about 11.6 ms CPU per minute more than the rule (4.8e-08 kWh at 15 W), and loses
nothing; the rule loses 0.074 F1 (0.906 → 0.832). Saved gCO₂ per hour = fast minutes × 4.8e-08 kWh ×
current carbon intensity. Expected F1 = 0.906 − 0.074 × share of fast minutes. Run the script on the demo
machine and change the numbers in `system-health.yml` if they are very different.

## Dashboard "AI & carbon"

| Row | Panels | Metrics |
| --- | --- | --- |
| AI model | model used (accurate / fast), events per hour, severity of the nights | `detector_minutes_total`, `triage_nights_total` |
| Model behaviour (UC6 A1) | average confidence now vs last week, minutes with confidence < 0.7, share of event minutes now vs last week | `detector_confidence`, `detector_minutes_total` |
| Carbon | gCO₂ per night, gCO₂ per LLM summary, carbon mode, detector paused, CO₂ per hour, carbon intensity per region | `detector_gco2_total`, `triage_llm_gco2_total`, `carbon_high_mode`, `detector_paused`, `carbon_intensity` |

The dashboard has a variable `datasource`, so it works with any Prometheus data source in Grafana.

## Alert rules

| Alert | When | Use case |
| --- | --- | --- |
| `ApneaEventShareDrift` | the share of event minutes (6 h) changed by more than 50 % against the same time last week, for 30 min | UC6 A1 |
| `ModelConfidenceDrift` | the average confidence of a model (6 h) moved by more than 0.1 against last week, for 30 min | UC6 A1 |
| `ModelLowConfidence` | more than 30 % of the minutes of a model (1 h) have confidence below 0.7, for 15 min | UC6 A1 |
| `DetectorPausedLong` | the detector waits for low carbon for more than 2 h, so the 08:00 deadline is in danger | UC5 |

Drift is only a sign. The team checks the data and then starts a retraining with `triggered_by = drift` (UC7).

System health (`system-health.yml`, UC6 A2):

| Alert | When | Use case |
| --- | --- | --- |
| `ServiceDown` | a service does not answer on `/metrics` for 2 min (not the device-simulator Job, it ends on purpose) | UC6 A2 |
| `AlertPathLag` | alert-check is more than 5 minutes of data behind, for 1 min (critical: alerts never wait) | UC3 |
| `AlertLatencyHigh` | p95 alert latency above 5 s, for 2 min | UC3 (NFR) |
| `AlertsDropped` | an alert could not be stored (no `raw_nights` row) | UC3 |
| `DetectorLagHigh` | more than 600 minutes wait in Kafka **while the detector is not paused**, for 15 min (waiting for low carbon is no error) | UC6 A2 |
| `DeadlineMissed` | a night finished after 08:00 | UC2 |
| `SimulatorDeliveryFailed` | Kafka refused raw-signals messages | UC1 |

## How to load it

Prometheus:
```yaml
rule_files:
  - /etc/prometheus/rules/*.yml
```
Grafana: put `grafana/dashboards/` into a dashboard provider (`/etc/grafana/provisioning/dashboards`) or import the JSON by hand.

## Tests

```
promtool check rules monitoring/prometheus/rules/*.yml
cd monitoring/prometheus/tests && promtool test rules ai-and-carbon.test.yml system-health.test.yml
promtool check config monitoring/prometheus/prometheus.yml monitoring/prometheus/prometheus-k8s.yml
pytest tests/monitoring
```
`tests/monitoring` checks that every metric in the rules and in the dashboards is really exported by one of our
services (or by Prometheus / the Kafka exporter), and that the scrape configs have the same jobs.
The GitHub Actions workflow `monitoring.yml` runs all three.
