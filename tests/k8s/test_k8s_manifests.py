"""K8s base: the manifests fit together (no cluster needed).

Checks the addresses in k8s/apnea-config.yaml against the Kafka / PostgreSQL of k8s/base/,
the 4 topics against docker-compose.yml and kafka/schemas/, the region labels, and that the
device-simulator image is built from git only.
"""

import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[2]
K8S = ROOT / "k8s"
TOPICS = {"raw-signals", "apnea-events", "alerts", "carbon-signal"}


def docs(path):
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def find(path, kind, name=None):
    found = [d for d in docs(path) if d["kind"] == kind
             and (name is None or d["metadata"]["name"] == name)]
    assert found, f"no {kind} {name or ''} in {path.relative_to(ROOT)}"
    return found


def config():
    return find(K8S / "apnea-config.yaml", "ConfigMap", "apnea-config")[0]["data"]


# ---------------------------------------------------------------- Kafka


def test_kafka_bootstrap_is_the_strimzi_service():
    kafka = find(K8S / "base" / "kafka.yaml", "Kafka")[0]
    listener = next(l for l in kafka["spec"]["kafka"]["listeners"] if not l["tls"])
    expected = f'{kafka["metadata"]["name"]}-kafka-bootstrap:{listener["port"]}'
    assert config()["KAFKA_BOOTSTRAP"] == expected


def test_node_pool_belongs_to_the_cluster():
    kafka = find(K8S / "base" / "kafka.yaml", "Kafka")[0]["metadata"]["name"]
    pool = find(K8S / "base" / "kafka.yaml", "KafkaNodePool")[0]
    assert pool["metadata"]["labels"]["strimzi.io/cluster"] == kafka
    assert set(pool["spec"]["roles"]) == {"controller", "broker"}


def test_the_5_topics():
    kafka = find(K8S / "base" / "kafka.yaml", "Kafka")[0]["metadata"]["name"]
    topics = {t["metadata"]["name"]: t for t in find(K8S / "base" / "kafka-topics.yaml", "KafkaTopic")}
    assert set(topics) == TOPICS
    for t in topics.values():
        assert t["metadata"]["labels"]["strimzi.io/cluster"] == kafka
        assert t["spec"]["replicas"] == 1                      # 1 broker
    assert topics["raw-signals"]["spec"]["partitions"] == 3   # HPA 1-3 detector pods
    hpa = find(K8S / "apnea-detector.yaml", "HorizontalPodAutoscaler")[0]
    assert hpa["spec"]["maxReplicas"] <= topics["raw-signals"]["spec"]["partitions"]


def test_topics_same_as_docker_compose_and_schemas():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    in_compose = dict(re.findall(r"--topic (\S+)\s+--partitions (\d+)", compose))
    topics = {t["metadata"]["name"]: t["spec"]["partitions"]
              for t in find(K8S / "base" / "kafka-topics.yaml", "KafkaTopic")}
    assert {k: int(v) for k, v in in_compose.items()} == topics
    schemas = {p.name.removesuffix("-value.schema.json")
               for p in (ROOT / "kafka" / "schemas").glob("*-value.schema.json")}
    assert schemas == TOPICS


# ---------------------------------------------------------------- PostgreSQL


def test_database_urls_point_to_the_postgres_service():
    service = find(K8S / "base" / "postgres.yaml", "Service", "postgres")[0]
    port = service["spec"]["ports"][0]["port"]
    sts = find(K8S / "base" / "postgres.yaml", "StatefulSet", "postgres")[0]
    env = {e["name"]: e.get("value") for e in sts["spec"]["template"]["spec"]["containers"][0]["env"]}
    secret = find(K8S / "apnea-config.yaml", "Secret", "apnea-db")[0]["stringData"]
    assert secret
    for service_name, url in secret.items():
        u = urlparse(url)
        assert (u.hostname, u.port) == ("postgres", port), service_name
        assert u.path == "/" + env["POSTGRES_DB"], service_name


def test_db_init_is_mounted():
    spec = find(K8S / "base" / "postgres.yaml", "StatefulSet", "postgres")[0]["spec"]["template"]["spec"]
    volume = next(v for v in spec["volumes"] if v["name"] == "db-init")
    assert volume["configMap"]["name"] == "db-init"
    mounts = {m["name"]: m["mountPath"] for m in spec["containers"][0]["volumeMounts"]}
    assert mounts["db-init"] == "/docker-entrypoint-initdb.d"
    # install.sh makes the ConfigMap from the folder, and the folder has the SQL files
    assert "create configmap db-init --from-file=db/init/" in (K8S / "base" / "install.sh").read_text()
    assert sorted(p.name for p in (ROOT / "db" / "init").glob("*.sql"))


# ---------------------------------------------------------------- nodes


def test_kind_nodes_have_the_3_regions():
    cluster = docs(K8S / "kind" / "cluster.yaml")[0]
    regions = [n.get("labels", {}).get("region") for n in cluster["nodes"] if n["role"] == "worker"]
    assert sorted(regions) == ["AT", "NO", "PL"]        # "NO" must stay a string, not False


def test_detector_prefers_a_known_region():
    dep = find(K8S / "apnea-detector.yaml", "Deployment")[0]
    terms = dep["spec"]["template"]["spec"]["affinity"]["nodeAffinity"][
        "preferredDuringSchedulingIgnoredDuringExecution"]
    expr = terms[0]["preference"]["matchExpressions"][0]
    assert expr["key"] == "region" and set(expr["values"]) <= {"AT", "NO", "PL"}


# ---------------------------------------------------------------- device-simulator


def test_simulator_job_reads_the_shared_config():
    job = find(K8S / "jobs" / "device-simulator.yaml", "Job")[0]
    assert job["spec"]["backoffLimit"] == 0                      # never send a night twice
    pod = job["spec"]["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    for c in pod["initContainers"] + pod["containers"]:
        assert {"configMapRef": {"name": "apnea-config"}} in c["envFrom"]
        assert c["image"] == "device-simulator:dev"


def test_simulator_image_is_built_from_git_only():
    dockerfile = (ROOT / "services" / "device-simulator" / "Dockerfile").read_text(encoding="utf-8")
    copies = [l.split()[1:] for l in dockerfile.splitlines() if l.startswith("COPY")]
    sources = [c[0] for c in copies if not c[0].startswith("--from")]
    # kafka/messages/ is ignored by git, so it must come from the build stage
    assert not any(s.startswith("kafka/messages") for s in sources)
    assert "data/03_to_kafka_messages.py" in dockerfile
    assert any(c[0] == "--from=messages" for c in copies)
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for s in sources:
        assert not any(s.startswith(i.rstrip("/")) for i in ignored), s


# ---------------------------------------------------------------- Aliénor's services

SERVICES = {"alert-check": 8002, "alert-service": 8003, "carbon-scheduler": 8004}


def deployment(name):
    return find(K8S / f"{name}.yaml", "Deployment", name)[0]


def container(name):
    return deployment(name)["spec"]["template"]["spec"]["containers"][0]


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_service_image_port_and_dockerfile_fit(name):
    c = container(name)
    assert c["image"] == f"{name}:dev" and c["imagePullPolicy"] == "IfNotPresent"
    port = SERVICES[name]
    assert c["ports"][0]["containerPort"] == port
    assert f"EXPOSE {port}" in (ROOT / "services" / name / "Dockerfile").read_text(encoding="utf-8")
    svc = find(K8S / f"{name}.yaml", "Service", name)[0]
    assert svc["spec"]["selector"] == {"app": name} and svc["spec"]["ports"][0]["port"] == port
    assert c["resources"]["requests"] and c["resources"]["limits"]


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_every_secret_key_exists(name):
    secret = find(K8S / "apnea-config.yaml", "Secret", "apnea-db")[0]["stringData"]
    for e in container(name).get("env", []):
        ref = e.get("valueFrom", {}).get("secretKeyRef")
        if ref:
            assert ref["name"] == "apnea-db" and ref["key"] in secret, (name, ref)


def test_db_users_match_the_table_owners():
    secret = find(K8S / "apnea-config.yaml", "Secret", "apnea-db")[0]["stringData"]
    users = (ROOT / "db" / "init" / "08_create_users.sql").read_text()
    for key in ("alert-service", "carbon-scheduler"):
        user = urlparse(secret[key]).username
        assert user == key.replace("-", "_") and f"'{user}'" in users


def test_prometheus_scrapes_the_metrics_port():
    for name, port in SERVICES.items():
        ann = deployment(name)["spec"]["template"]["metadata"]["annotations"]
        assert ann["prometheus.io/scrape"] == "true" and ann["prometheus.io/port"] == str(port)
    job = find(K8S / "jobs" / "device-simulator.yaml", "Job")[0]["spec"]["template"]
    assert job["metadata"]["annotations"]["prometheus.io/port"] == "8005"


def test_carbon_scheduler_may_only_patch_the_detector_and_start_training():
    docs_ = docs(K8S / "carbon-scheduler.yaml")
    role = next(d for d in docs_ if d["kind"] == "Role")
    for rule in role["rules"]:
        if rule["resources"] == ["jobs"]:                       # start the training Job (ADR 0005)
            assert rule["apiGroups"] == ["batch"] and set(rule["verbs"]) <= {"create", "list"}
        elif rule["resources"] == ["cronjobs"]:
            assert rule["resourceNames"] == ["model-trainer"] and rule["verbs"] == ["get"]
        else:
            assert rule["resourceNames"] == ["apnea-detector"] and set(rule["verbs"]) <= {"get", "patch"}
    binding = next(d for d in docs_ if d["kind"] == "RoleBinding")
    sa = deployment("carbon-scheduler")["spec"]["template"]["spec"]["serviceAccountName"]
    assert binding["subjects"][0]["name"] == sa and binding["roleRef"]["name"] == role["metadata"]["name"]
    env = {e["name"]: e.get("value") for e in container("carbon-scheduler")["env"]}
    assert env["K8S_ACTUATE"] == "1"
    hpa = find(K8S / "apnea-detector.yaml", "HorizontalPodAutoscaler")[0]
    assert int(env["MAX_PODS_LOW"]) == hpa["spec"]["maxReplicas"] and int(env["MAX_PODS_HIGH"]) >= 1
    assert deployment("carbon-scheduler")["spec"]["replicas"] == 1


def test_carbon_scheduler_patch_fits_the_detector_manifest():
    """The patch of carbon_scheduler.py has the same shape as the affinity in apnea-detector.yaml."""
    pytest.importorskip("jsonschema")                          # carbon_scheduler.py needs it
    import carbon_scheduler as C
    patch = C.affinity_patch("PL")["spec"]["template"]["spec"]["affinity"]
    have = find(K8S / "apnea-detector.yaml", "Deployment")[0]["spec"]["template"]["spec"]["affinity"]
    assert set(patch) == set(have) and set(patch["nodeAffinity"]) == set(have["nodeAffinity"])
    term_p = patch["nodeAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"][0]
    term_h = have["nodeAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"][0]
    assert term_p["preference"]["matchExpressions"][0]["key"] == term_h["preference"]["matchExpressions"][0]["key"]


def test_alert_path_is_never_moved_or_scaled():
    """ADR 0002: alert-check and alert-service have no node affinity and no HPA."""
    for name in ("alert-check", "alert-service"):
        assert "affinity" not in deployment(name)["spec"]["template"]["spec"]
        assert not [d for d in docs(K8S / f"{name}.yaml") if d["kind"] == "HorizontalPodAutoscaler"]


def test_apps_sh_builds_and_waits_for_every_service():
    apps = (K8S / "apps.sh").read_text()
    for name in SERVICES:
        assert name in re.search(r'IMAGES="([^"]+)"', apps).group(1)
        assert name in re.search(r'DEPLOYMENTS="([^"]+)"', apps).group(1)


# ---------------------------------------------------------------- monitoring (k8s/monitoring/)


def test_monitoring_configmaps_are_made_by_install_sh():
    install = (K8S / "monitoring" / "install.sh").read_text()
    made = set(re.findall(r"^cm ([a-z-]+) ", install, re.M))
    used = set()
    for f in ("prometheus.yaml", "grafana.yaml"):
        for d in docs(K8S / "monitoring" / f):
            if d["kind"] == "Deployment":
                used |= {v["configMap"]["name"] for v in d["spec"]["template"]["spec"]["volumes"]}
    assert used and used <= made
    for path in re.findall(r"--from-file=(?:[\w.]+=)?(monitoring/[\w/.-]+)", install):
        assert (ROOT / path.rstrip("/")).exists() or list(ROOT.glob(path)), path


def test_kafka_exporter_uses_the_strimzi_bootstrap():
    dep = find(K8S / "monitoring" / "kafka-exporter.yaml", "Deployment")[0]
    args = dep["spec"]["template"]["spec"]["containers"][0]["args"]
    assert f"--kafka.server={config()['KAFKA_BOOTSTRAP']}" in args
    assert dep["spec"]["template"]["metadata"]["annotations"]["prometheus.io/port"] == "9308"


def test_prometheus_keeps_a_week_for_the_drift_rules():
    dep = find(K8S / "monitoring" / "prometheus.yaml", "Deployment")[0]
    args = " ".join(dep["spec"]["template"]["spec"]["containers"][0]["args"])
    days = int(re.search(r"retention.time=(\d+)d", args).group(1))
    assert days > 7                                            # rules use "offset 1w"


# ---------------------------------------------------------------- doctor-dashboard (UC4)
def test_dashboard_image_port_secret_and_apps():
    c = container("doctor-dashboard")
    assert c["image"] == "doctor-dashboard:dev" and c["ports"][0]["containerPort"] == 8501
    ref = c["env"][0]["valueFrom"]["secretKeyRef"]
    secret = find(K8S / "apnea-config.yaml", "Secret", "apnea-db")[0]["stringData"]
    assert ref == {"name": "apnea-db", "key": "doctor-dashboard"}
    assert secret["doctor-dashboard"].startswith("postgresql://doctor_dashboard:")   # writes only decisions
    assert "8501" in (ROOT / "services" / "doctor-dashboard" / "Dockerfile").read_text()
    apps = (K8S / "apps.sh").read_text()
    assert "doctor-dashboard" in apps.split("IMAGES=")[1].split("\n")[0]
    assert "doctor-dashboard" in apps.split("DEPLOYMENTS=")[1].split("\n")[0]
