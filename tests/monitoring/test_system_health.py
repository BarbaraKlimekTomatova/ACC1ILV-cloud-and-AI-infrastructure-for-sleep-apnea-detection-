"""Checks of the "System health" monitoring (Aliénor): rules, dashboard, Prometheus and Grafana setup.

Same idea as test_monitoring_files.py: no Prometheus needed, every metric in a query must be
exported by one of our services, be a recording rule, or come from Prometheus itself (up) or
the Kafka exporter. promtool checks the PromQL itself (workflow monitoring.yml)."""
import json
import re
from pathlib import Path

import pytest

from test_monitoring_files import PROMQL_WORDS, exported_metrics, metrics_in

ROOT = Path(__file__).resolve().parents[2]
MON = ROOT / "monitoring"
RULES = MON / "prometheus/rules/system-health.yml"
DASHBOARD = MON / "grafana/dashboards/system-health.json"

# metrics that do not come from our services
EXTERNAL = {"up",                                                  # Prometheus itself
            "kafka_consumergroup_lag_sum", "kafka_topic_partition_current_offset"}   # kafka-exporter
WORDS = PROMQL_WORDS | {"scalar", "le"}


def queried(expr):
    return {m for m in metrics_in(expr) if m not in WORDS and not re.fullmatch(r"[0-9.e+-]+", m)}


@pytest.fixture(scope="module")
def yaml():
    return pytest.importorskip("yaml")


@pytest.fixture(scope="module")
def rules(yaml):
    return yaml.safe_load(RULES.read_text())


@pytest.fixture(scope="module")
def all_recorded(yaml):
    names = set()
    for f in (MON / "prometheus/rules").glob("*.yml"):
        names |= {r["record"] for g in yaml.safe_load(f.read_text())["groups"] for r in g["rules"] if "record" in r}
    return names


@pytest.fixture(scope="module")
def dashboard():
    return json.loads(DASHBOARD.read_text(encoding="utf-8"))


def test_new_service_metrics_are_exported():
    names = exported_metrics()
    for m in ("simulator_messages_sent_total", "simulator_messages_failed_total", "carbon_detector_max_pods",
              "alert_service_latency_seconds_bucket", "alert_service_dropped_total"):
        assert m in names, m


def test_rules_use_known_metrics(rules, all_recorded):
    known = exported_metrics() | all_recorded | EXTERNAL
    for g in rules["groups"]:
        for r in g["rules"]:
            assert queried(r["expr"]) <= known, (r.get("record") or r.get("alert"), queried(r["expr"]) - known)


def test_recording_rules_follow_the_naming_convention(rules):
    for g in rules["groups"]:
        for r in g["rules"]:
            if "record" in r:
                assert re.fullmatch(r"[a-z]+:[a-z0-9_]+(:\d+[mhd]|:sum)", r["record"]), r["record"]


def test_system_health_alerts(rules):
    alerts = {r["alert"]: r for g in rules["groups"] for r in g["rules"] if "alert" in r}
    assert set(alerts) >= {"ServiceDown", "AlertPathLag", "AlertLatencyHigh", "AlertsDropped",
                           "DetectorLagHigh", "DeadlineMissed"}
    for a in alerts.values():
        assert a["labels"]["severity"] in ("warning", "critical")
        assert a["labels"]["use_case"].startswith("UC") and a["annotations"]["summary"]
    assert "> 5" in alerts["AlertLatencyHigh"]["expr"]                 # NFR: alert within 5 s
    assert "detector_paused" in alerts["DetectorLagHigh"]["expr"]       # waiting for low carbon is no error
    assert 'job!="device-simulator"' in alerts["ServiceDown"]["expr"]   # the Job ends on purpose


def test_trade_off_constants_match_the_model_comparison(rules):
    """0.906 / 0.074 = F1 of the accurate model / F1 lost with the rule (services/common/fast_model.py)."""
    import fast_model as FM
    text = RULES.read_text()
    assert "0.906 - 0.074" in text
    assert "F1 0.832" in Path(FM.__file__).read_text() and round(0.906 - 0.074, 3) == 0.832


def test_dashboard_is_valid(dashboard):
    assert dashboard["uid"] == "system-health" and dashboard["title"] == "System health"
    ids = [p["id"] for p in dashboard["panels"]]
    assert len(ids) == len(set(ids))
    for p in dashboard["panels"]:
        if p["type"] == "row":
            continue
        assert p["targets"] and p["datasource"]["uid"] == "${datasource}"
        g = p["gridPos"]
        assert g["x"] + g["w"] <= 24


def test_dashboard_uses_known_metrics(dashboard, all_recorded):
    known = exported_metrics() | all_recorded | EXTERNAL
    for p in dashboard["panels"]:
        for t in p.get("targets", []):
            assert queried(t["expr"]) <= known, (p["title"], queried(t["expr"]) - known)


def test_dashboard_shows_what_uc6_a2_asks_for(dashboard):
    exprs = " ".join(t["expr"] for p in dashboard["panels"] for t in p.get("targets", []))
    for needed in ("up", "kafka:lag:sum", "alert:latency_p95:5m", "carbon_intensity", "carbon_decisions_total",
                   "carbon:gco2_saved_by_fast:1h", "detector:f1_expected:1h", "simulator_messages_sent_total",
                   "triage_deadline_missed_total"):
        assert needed in exprs, needed


def test_prometheus_scrapes_every_service_with_the_same_jobs(yaml):
    compose = yaml.safe_load((MON / "prometheus/prometheus.yml").read_text())
    jobs = {j["job_name"]: j["static_configs"][0]["targets"][0] for j in compose["scrape_configs"]}
    ports = {"apnea-detector": 8000, "ahi-triage": 8001, "alert-check": 8002, "alert-service": 8003,
             "carbon-scheduler": 8004, "device-simulator": 8005, "kafka-exporter": 9308}
    assert jobs == {j: f"{j}:{p}" for j, p in ports.items()}
    k8s = yaml.safe_load((MON / "prometheus/prometheus-k8s.yml").read_text())
    relabel = k8s["scrape_configs"][0]["relabel_configs"]
    assert any(r.get("target_label") == "job" and r["source_labels"] == ["__meta_kubernetes_pod_label_app"]
               for r in relabel)


def test_grafana_provisioning(yaml):
    ds = yaml.safe_load((MON / "grafana/provisioning/datasources/prometheus.yml").read_text())["datasources"][0]
    assert ds["type"] == "prometheus" and ds["url"] == "http://prometheus:9090"
    prov = yaml.safe_load((MON / "grafana/provisioning/dashboards/dashboards.yml").read_text())["providers"][0]
    assert prov["options"]["path"] == "/var/lib/grafana/dashboards"
