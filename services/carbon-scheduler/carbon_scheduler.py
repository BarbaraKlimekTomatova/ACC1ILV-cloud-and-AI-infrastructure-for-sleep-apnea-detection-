"""carbon-scheduler (UC5, ADR 0003, ADR 0004). Owner: Aliénor.

    python services/carbon-scheduler/carbon_scheduler.py                  # real time
    SPEED=60 START_TIME=22:00 python services/carbon-scheduler/carbon_scheduler.py   # demo: 1 s = 1 min
    FORCE_MODE=high_carbon python services/carbon-scheduler/carbon_scheduler.py     # demo: always dirty

Simulates the carbon intensity (gCO2/kWh) of three regions and tells the other services
where and how to run, on the Kafka topic `carbon-signal`
(kafka/schemas/carbon-signal-value.schema.json, key = region):

    {"region": "NO", "carbon_intensity": 31.2, "mode": "low_carbon", "sent_at": "..."}

Simulated intensity (a daily curve + a little noise, or a CSV with CARBON_CSV):
    NO   hydro power, 20 - 40, always clean
    AT   hydro + gas, 120 at 13:00 (sun) - 380 at 01:00 (gas at night)
    PL   coal, 550 at 13:00 - 750 at 01:00, always dirty

Every STEP_S seconds:
  1. read the intensity of every region (REGIONS, default AT,NO,PL)
  2. region: stay, unless another region is cleaner by more than MOVE_THRESHOLD (20 %) and the
     last move was at least MIN_MOVE_MINUTES (15) simulated minutes ago (ADR 0004, no ping-pong)
  3. mode: high_carbon if the intensity of that region is above HIGH_CARBON_THRESHOLD (300)
  4. send carbon-signal when the region or the mode changes, or the intensity moved by more
     than RESEND_PCT (10 %) since the last message (the detector uses it for the gCO2 of a night)
  5. log the decision in the table carbon_decisions (pause / resume / move / scale), as DB user
     carbon_scheduler (ADR 0007). USE_DB=0 = no database.
  6. Kubernetes (K8S_ACTUATE=1, ADR 0003 / 0004): make the cluster follow the decision
       region -> patch the nodeAffinity of the apnea-detector Deployment to that region;
                 Kubernetes moves the pod with a rolling update (Kafka keeps the offsets)
       mode   -> patch maxReplicas of the detector HPA: MAX_PODS_LOW (3) in low_carbon,
                 MAX_PODS_HIGH (1) in high_carbon, logged as "scale"
     Reconcile style: what was applied is remembered, a failed patch is tried again next step.
  7. training (K8S_ACTUATE=1, ADR 0005, UC7): in low_carbon, when the newest model in
     model_versions is older than TRAIN_EVERY_DAYS (7), create a Job from the suspended CronJob
     model-trainer. So the weekly training runs only in a low-carbon window and nobody waits for one.
     Not again while a training Job runs, and at most every TRAIN_RETRY_H (6) hours.
     Needs the ServiceAccount carbon-scheduler (k8s/carbon-scheduler.yaml: patch the detector
     deployment and hpa, read the CronJob model-trainer, create and list Jobs).

With NO in REGIONS the cleanest region is always NO, so the mode is always low_carbon.
To show high_carbon in the demo: REGIONS=AT,PL (AT is dirty at night) or FORCE_MODE=high_carbon.

The detector also writes the region of carbon-signal into apnea-events / results.

The file has two halves:
  1. the logic (clock, intensity, decision, Kubernetes patches, training due): no Kafka, no database,
     no cluster, so the tests run without them
  2. Kafka, PostgreSQL, Kubernetes API, Prometheus metrics and the start
"""

import csv
import json
import logging
import math
import os
import random
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------- settings
env = os.environ.get
KAFKA = env("KAFKA_BOOTSTRAP", "localhost:9092")                     # kafka:29092 inside Docker
TOPIC = env("TOPIC", "carbon-signal")
DATABASE_URL = env("DATABASE_URL", "postgresql://carbon_scheduler:dev_carbon_scheduler@localhost:5432/sleep_apnea")
USE_DB = env("USE_DB", "1") == "1"
SCHEMA_DIR = Path(env("SCHEMA_DIR", str(ROOT / "kafka" / "schemas")))
TZ = ZoneInfo(env("TZ_LOCAL", "Europe/Vienna"))

REGIONS = [r.strip() for r in env("REGIONS", "AT,NO,PL").split(",") if r.strip()]
HIGH_CARBON_THRESHOLD = float(env("HIGH_CARBON_THRESHOLD", "300"))  # gCO2/kWh
MOVE_THRESHOLD = float(env("MOVE_THRESHOLD", "0.2"))                 # other region 20 % cleaner
MIN_MOVE_MINUTES = float(env("MIN_MOVE_MINUTES", "15"))              # simulated minutes between moves
RESEND_PCT = float(env("RESEND_PCT", "10"))
FORCE_MODE = env("FORCE_MODE") or None                               # low_carbon / high_carbon / empty
CARBON_CSV = env("CARBON_CSV") or None                               # columns: time (HH:MM), AT, NO, PL
NOISE_PCT = float(env("NOISE_PCT", "3"))
SEED = int(env("SEED", "42"))

STEP_S = float(env("STEP_S", "5"))                                   # real seconds between readings
SPEED = float(env("SPEED", "1"))                                     # simulated seconds per real second
START_TIME = env("START_TIME") or None                               # HH:MM, empty = now
METRICS_PORT = int(env("METRICS_PORT", "8004"))

# Kubernetes (step 6): off by default, so docker compose and the tests never touch a cluster
K8S_ACTUATE = env("K8S_ACTUATE", "0") == "1"
K8S_NAMESPACE = env("K8S_NAMESPACE") or None                         # empty = the pod's namespace
DETECTOR_DEPLOYMENT = env("DETECTOR_DEPLOYMENT", "apnea-detector")
DETECTOR_HPA = env("DETECTOR_HPA", "apnea-detector")
REGION_LABEL = env("REGION_LABEL", "region")                         # node label (k8s/kind/cluster.yaml)
MAX_PODS_LOW = int(env("MAX_PODS_LOW", "3"))                         # raw-signals has 3 partitions
MAX_PODS_HIGH = int(env("MAX_PODS_HIGH", "1"))
TRAINER_CRONJOB = env("TRAINER_CRONJOB", "model-trainer")           # template of the training Job (UC7)
TRAIN_EVERY_DAYS = float(env("TRAIN_EVERY_DAYS", "7"))               # weekly training (ADR 0005); 0 = off
TRAIN_RETRY_H = float(env("TRAIN_RETRY_H", "6"))                     # after starting a Job, wait this long
TRAIN_CHECK_S = float(env("TRAIN_CHECK_S", "300"))                   # how often model_versions is read

LOW, HIGH = "low_carbon", "high_carbon"
log = logging.getLogger("carbon-scheduler")
SIGNAL_SCHEMA = Draft202012Validator(json.loads((SCHEMA_DIR / "carbon-signal-value.schema.json").read_text()))


# ================================================================ 1. LOGIC (no Kafka, no database)

class SimClock:
    """Simulated local time: starts at START_TIME (or now) and runs SPEED times faster."""

    def __init__(self, start_time=None, speed=1.0, real=time.monotonic):
        self.real, self.speed, self.t0 = real, speed, real()
        now = datetime.now(TZ)
        if start_time:
            h, m = (int(x) for x in start_time.split(":"))
            now = now.replace(hour=h, minute=m, second=0, microsecond=0)
        self.start = now

    def now(self):
        return self.start + timedelta(seconds=(self.real() - self.t0) * self.speed)


# daily curve per region: (mean, swing, hour of the peak). Peak at night, low at 13:00 (sun).
PROFILES = {
    "NO": (30.0, 10.0, 1.0),
    "AT": (250.0, 130.0, 1.0),
    "PL": (650.0, 100.0, 1.0),
}


def curve(region, when):
    """Intensity without noise at local time `when` (a datetime)."""
    mean, swing, peak = PROFILES[region]
    hour = when.hour + when.minute / 60 + when.second / 3600
    return mean + swing * math.cos(2 * math.pi * (hour - peak) / 24)


class Simulated:
    """Daily curve + a little noise (seeded, so a demo can be repeated)."""

    def __init__(self, regions, noise_pct=NOISE_PCT, seed=SEED):
        unknown = set(regions) - set(PROFILES)
        if unknown or not regions:
            raise ValueError(f"unknown regions {sorted(unknown)}, use AT, NO, PL")
        self.regions, self.noise, self.rng = regions, noise_pct / 100, random.Random(seed)

    def read(self, when):
        return {r: round(max(0.0, curve(r, when) * (1 + self.rng.uniform(-self.noise, self.noise))), 1)
                for r in self.regions}


class CsvReplay:
    """CSV replay: one row per time of day (HH:MM), a column per region, linear in between."""

    def __init__(self, path, regions):
        self.regions, self.rows = regions, []
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                h, m = (int(x) for x in r["time"].split(":"))
                self.rows.append((h * 60 + m, {g: float(r[g]) for g in regions}))
        self.rows.sort(key=lambda x: x[0])
        if not self.rows:
            raise ValueError(f"{path} has no rows")

    def read(self, when):
        t = when.hour * 60 + when.minute + when.second / 60
        rows = self.rows + [(self.rows[0][0] + 1440, self.rows[0][1])]     # wrap around midnight
        if t < rows[0][0]:
            t += 1440
        for (t1, a), (t2, b) in zip(rows, rows[1:]):
            if t1 <= t <= t2:
                w = 0 if t2 == t1 else (t - t1) / (t2 - t1)
                return {g: round(a[g] + w * (b[g] - a[g]), 1) for g in self.regions}
        return dict(self.rows[-1][1])


class Scheduler:
    """Decides region and mode from the intensities; remembers the last move and the last message."""

    def __init__(self, threshold=HIGH_CARBON_THRESHOLD, move_threshold=MOVE_THRESHOLD,
                 min_move_minutes=MIN_MOVE_MINUTES, resend_pct=RESEND_PCT, force_mode=FORCE_MODE):
        if force_mode not in (None, LOW, HIGH):
            raise ValueError(f"FORCE_MODE must be {LOW}, {HIGH} or empty, not {force_mode!r}")
        self.threshold, self.move_threshold = threshold, move_threshold
        self.min_move = timedelta(minutes=min_move_minutes)
        self.resend, self.force = resend_pct / 100, force_mode
        self.region = self.mode = self.last_move = self.last_sent = None

    def step(self, intensities, now):
        """intensities {region: g/kWh} + simulated time -> (message or None, decisions).
        decisions = rows for carbon_decisions: dicts with action, region, carbon_intensity, reason."""
        best = min(intensities, key=intensities.get)
        decisions = []

        # ---- region (ADR 0004)
        if self.region is None or self.region not in intensities:
            self.region, self.last_move = best, now
        elif best != self.region:
            cur, new = intensities[self.region], intensities[best]
            cleaner = cur > 0 and (cur - new) / cur > self.move_threshold
            waited = now - self.last_move >= self.min_move
            if cleaner and waited:
                decisions.append({"action": "move", "region": best, "carbon_intensity": new,
                                  "reason": f"{best} {new:.0f} is {100 * (cur - new) / cur:.0f} % cleaner "
                                            f"than {self.region} {cur:.0f}"})
                self.region, self.last_move = best, now

        # ---- mode (ADR 0003)
        value = intensities[self.region]
        mode = self.force or (HIGH if value > self.threshold else LOW)
        if mode != self.mode:
            why = (f"FORCE_MODE={self.force}" if self.force else
                   f"intensity {value:.0f} {'>' if mode == HIGH else '<='} {self.threshold:.0f} in {self.region}")
            decisions.append({"action": "pause" if mode == HIGH else "resume", "region": self.region,
                              "carbon_intensity": value, "reason": why})

        # ---- message: on a change, or when the intensity moved enough
        changed = mode != self.mode or (self.last_sent and self.last_sent["region"] != self.region)
        moved = (self.last_sent is not None and self.last_sent["carbon_intensity"] > 0 and
                 abs(value - self.last_sent["carbon_intensity"]) / self.last_sent["carbon_intensity"] > self.resend)
        self.mode = mode
        if self.last_sent is None or changed or moved:
            msg = {"region": self.region, "carbon_intensity": value, "mode": mode,
                   "sent_at": datetime.now(timezone.utc).isoformat()}
            SIGNAL_SCHEMA.validate(msg)
            self.last_sent = msg
            return msg, decisions
        return None, decisions


# ---------------------------------------------------------------- Kubernetes patches (step 6)
def affinity_patch(region, label=REGION_LABEL):
    """Patch for the detector Deployment: prefer nodes with region=<region> (ADR 0004).
    "preferred", like k8s/apnea-detector.yaml, so the pod still starts if that node is full.
    The list is replaced as a whole (no merge key), so the old region is gone."""
    return {"spec": {"template": {"spec": {"affinity": {"nodeAffinity": {
        "preferredDuringSchedulingIgnoredDuringExecution": [{
            "weight": 100,
            "preference": {"matchExpressions": [{"key": label, "operator": "In", "values": [region]}]},
        }]}}}}}}


def max_pods(mode, low=MAX_PODS_LOW, high=MAX_PODS_HIGH):
    return high if mode == HIGH else low


def hpa_patch(n):
    return {"spec": {"maxReplicas": int(n)}}


def reconcile(scheduler, kube, applied):
    """Make the cluster follow the scheduler. `applied` = {"region", "max_pods"} already in the
    cluster (updated here). Returns rows for carbon_decisions ("scale"). A failed patch is
    logged and tried again at the next step."""
    rows = []
    region, n = scheduler.region, max_pods(scheduler.mode)
    if region and region != applied.get("region"):
        try:
            kube.patch_deployment(affinity_patch(region))
            applied["region"] = region
        except Exception:  # noqa: BLE001  the signal must go on, the next step tries again
            log.exception("could not move %s to %s", DETECTOR_DEPLOYMENT, region)
    if scheduler.mode and n != applied.get("max_pods"):
        try:
            kube.patch_hpa(hpa_patch(n))
            old, applied["max_pods"] = applied.get("max_pods"), n
            rows.append({"action": "scale", "region": region, "carbon_intensity": None,
                         "reason": f"max detector pods {old if old is not None else '?'} -> {n} ({scheduler.mode})"})
        except Exception:  # noqa: BLE001
            log.exception("could not set maxReplicas of %s to %s", DETECTOR_HPA, n)
    return rows


def make_source():
    return CsvReplay(CARBON_CSV, REGIONS) if CARBON_CSV else Simulated(REGIONS)


def encode(message):
    return json.dumps(message, separators=(",", ":")).encode()


# ================================================================ 2. KAFKA, DATABASE, METRICS, START

class CarbonDecisions:
    """Table carbon_decisions (db/init/07_carbon_decisions.sql), INSERT only (ADR 0007)."""

    def __init__(self, url):
        import psycopg
        self.conn = psycopg.connect(url, autocommit=True)

    def insert(self, d, at):
        self.conn.execute("INSERT INTO carbon_decisions (at, action, region, carbon_intensity, reason) "
                          "VALUES (%s, %s, %s, %s, %s)",
                          (at, d["action"], d["region"], d["carbon_intensity"], d["reason"]))

    def last_trained(self):
        """Newest trained_at in model_versions (every DB user may read every table, ADR 0007)."""
        return self.conn.execute("SELECT max(trained_at) FROM model_versions WHERE model = 'accurate'").fetchone()[0]


class Kube:
    """What the carbon-scheduler may do in the cluster (RBAC in k8s/carbon-scheduler.yaml):
    patch the detector Deployment and HPA, start a training Job from the CronJob model-trainer.
    The client would send a dict as a JSON patch (a list of operations), so the content type
    is set: strategic merge patch, the same as `kubectl patch`."""

    PATCH = "application/strategic-merge-patch+json"

    def __init__(self, namespace=K8S_NAMESPACE):
        from kubernetes import client, config
        try:
            config.load_incluster_config()
            ns_file = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")
            default_ns = ns_file.read_text().strip() if ns_file.exists() else "default"
        except config.ConfigException:
            config.load_kube_config()                     # from the laptop: kubectl's context
            default_ns = "default"
        self.ns = namespace or default_ns
        self.apps, self.autoscaling, self.batch = client.AppsV1Api(), client.AutoscalingV2Api(), client.BatchV1Api()
        self.api = client.ApiClient()

    def patch_deployment(self, body):
        self.apps.patch_namespaced_deployment(DETECTOR_DEPLOYMENT, self.ns, body, _content_type=self.PATCH)
        log.info("patched deployment/%s: region %s", DETECTOR_DEPLOYMENT,
                 body["spec"]["template"]["spec"]["affinity"]["nodeAffinity"]
                 ["preferredDuringSchedulingIgnoredDuringExecution"][0]["preference"]["matchExpressions"][0]["values"][0])

    def patch_hpa(self, body):
        self.autoscaling.patch_namespaced_horizontal_pod_autoscaler(DETECTOR_HPA, self.ns, body,
                                                                    _content_type=self.PATCH)
        log.info("patched hpa/%s: maxReplicas %s", DETECTOR_HPA, body["spec"]["maxReplicas"])

    def start_training(self, now):
        """Create a Job from the CronJob model-trainer, unless a training Job still runs."""
        jobs = self.batch.list_namespaced_job(self.ns, label_selector="app=model-trainer").items
        if any(j.status and j.status.active for j in jobs):
            log.info("a training Job is still running, no new one")
            return None
        cj = self.batch.read_namespaced_cron_job(TRAINER_CRONJOB, self.ns)
        spec = self.api.sanitize_for_serialization(cj.spec.job_template.spec)
        body = trainer_job(TRAINER_CRONJOB, cj.metadata.uid, spec, now)
        self.batch.create_namespaced_job(self.ns, body)
        return body["metadata"]["name"]


# ---------------------------------------------------------------- training in a low-carbon window (step 7)
def training_due(mode, last_trained, last_started, now, every_days=TRAIN_EVERY_DAYS, retry_h=TRAIN_RETRY_H):
    """True if the weekly training should start now (ADR 0005): only in low_carbon, when the
    newest model is older than every_days (or there is none), and not right after a start."""
    if every_days <= 0 or mode != LOW:
        return False
    if last_started is not None and now - last_started < timedelta(hours=retry_h):
        return False
    return last_trained is None or now - last_trained >= timedelta(days=every_days)


def trainer_job(cronjob, uid, job_spec, now):
    """Job body from the CronJob, like `kubectl create job --from=cronjob/model-trainer`."""
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": f"{cronjob}-carbon-{now:%Y%m%d-%H%M%S}",
                         "labels": {"app": "model-trainer", "started-by": "carbon-scheduler"},
                         "annotations": {"cronjob.kubernetes.io/instantiate": "manual"},
                         "ownerReferences": [{"apiVersion": "batch/v1", "kind": "CronJob", "name": cronjob,
                                              "uid": uid, "controller": True}]},
            "spec": job_spec}


def maybe_train(scheduler, kube, last_trained, state, now):
    """Start the training Job if it is due. `last_trained()` = newest trained_at in model_versions.
    `state` keeps the time of the last check and the last start. Returns the Job name or None."""
    if scheduler.mode != LOW or TRAIN_EVERY_DAYS <= 0:
        return None
    if state.get("checked") and (now - state["checked"]).total_seconds() < TRAIN_CHECK_S:
        return None
    state["checked"] = now
    try:
        if not training_due(scheduler.mode, last_trained(), state.get("started"), now):
            return None
        name = kube.start_training(now)
    except Exception:  # noqa: BLE001  no training this time, the next check tries again
        log.exception("could not start the training Job")
        return None
    if name:
        state["started"] = now
        log.info("low_carbon in %s: started training Job %s (UC7)", scheduler.region, name)
    return name


def run(producer, source, scheduler, clock, db, stop, metrics=None, sleep=time.sleep, kube=None):
    applied, training = {}, {}
    while not stop():
        now = clock.now()
        values = source.read(now)
        msg, decisions = scheduler.step(values, now)
        if kube:
            decisions += reconcile(scheduler, kube, applied)
            if metrics and applied.get("max_pods") is not None:
                metrics["max_pods"].set(applied["max_pods"])
            last_trained = getattr(db, "last_trained", None)          # no database = no training
            if last_trained and maybe_train(scheduler, kube, last_trained, training,
                                            datetime.now(timezone.utc)) and metrics:
                metrics["trainings"].inc()
        if metrics:
            for r, v in values.items():
                metrics["intensity"].labels(r).set(v)
            metrics["high"].set(scheduler.mode == HIGH)
        for d in decisions:
            log.info("%s %s: %s", now.strftime("%H:%M"), d["action"], d["reason"])
            if d["carbon_intensity"] is None:
                d["carbon_intensity"] = values.get(d["region"])
            if metrics:
                metrics["decisions"].labels(d["action"]).inc()
            if db:
                try:
                    db.insert(d, datetime.now(timezone.utc))
                except Exception:  # noqa: BLE001  the signal is more important than the log row
                    log.exception("carbon_decisions insert")
        if msg:
            producer.produce(TOPIC, key=msg["region"], value=encode(msg))
            producer.flush(5)
            log.info("%s sent %s %s %.0f g/kWh   (%s)", now.strftime("%H:%M"), msg["mode"], msg["region"],
                     msg["carbon_intensity"], ", ".join(f"{r} {v:.0f}" for r, v in values.items()))
        sleep(STEP_S)
    producer.flush(10)


def main():
    from confluent_kafka import Producer
    from prometheus_client import Counter, Gauge, start_http_server
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    start_http_server(METRICS_PORT)
    metrics = {"intensity": Gauge("carbon_intensity", "simulated gCO2/kWh", ["region"]),
               "high": Gauge("carbon_high_mode", "1 while the mode is high_carbon"),
               "decisions": Counter("carbon_decisions_total", "pause / resume / move / scale", ["action"]),
               "max_pods": Gauge("carbon_detector_max_pods", "maxReplicas set on the detector HPA"),
               "trainings": Counter("carbon_trainings_started_total", "training Jobs started in a low-carbon window")}
    clock = SimClock(START_TIME, SPEED)
    db = None
    if USE_DB:
        try:
            db = CarbonDecisions(DATABASE_URL)
        except Exception:  # noqa: BLE001
            log.exception("no database, carbon_decisions is not written")
    stopping = []
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stopping.append(1))
    log.info("carbon-scheduler: regions %s, threshold %.0f g/kWh, %s, simulated time %s x%g%s",
             ",".join(REGIONS), HIGH_CARBON_THRESHOLD, f"CSV {CARBON_CSV}" if CARBON_CSV else "daily curve",
             clock.now().strftime("%H:%M"), SPEED, f", FORCE_MODE={FORCE_MODE}" if FORCE_MODE else "")
    kube = None
    if K8S_ACTUATE:
        try:
            kube = Kube()
            log.info("Kubernetes: moves deployment/%s, scales hpa/%s (max %s / %s pods), starts training "
                     "from cronjob/%s every %g days in low_carbon, namespace %s",
                     DETECTOR_DEPLOYMENT, DETECTOR_HPA, MAX_PODS_LOW, MAX_PODS_HIGH, TRAINER_CRONJOB,
                     TRAIN_EVERY_DAYS, kube.ns)
        except Exception:  # noqa: BLE001  without a cluster the signal still goes out
            log.exception("no Kubernetes API, the detector is not moved or scaled")
    producer = Producer({"bootstrap.servers": KAFKA, "enable.idempotence": True})
    try:
        run(producer, make_source(), Scheduler(), clock, db, lambda: bool(stopping), metrics, kube=kube)
    except Exception:  # noqa: BLE001
        log.exception("carbon-scheduler crashed")
        sys.exit(1)


if __name__ == "__main__":
    main()
