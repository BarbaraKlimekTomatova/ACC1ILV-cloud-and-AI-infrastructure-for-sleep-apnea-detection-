"""apnea-detector (UC2, UC5). Owner: Barbara.

    python services/apnea-detector/detector.py

Four loops (threads) in one process:
  store     group apnea-raw-store, NEVER paused (ADR 0002):
            raw-signals -> raw_nights (row at the first minute, then every minute)
  model     every MODEL_CHECK_S: newest approved accurate model in model_versions (UC7 -> UC2)
  carbon    reads carbon-signal, keeps the newest mode (ADR 0003)
  analysis  group apnea-detector, paused in high_carbon while 08:00 is far:
            raw-signals -> NightFeatures + model -> apnea-events

The file has two halves:
  1. the logic (carbon rule, demo clock, models, analysis): no Kafka, no database,
     so the tests run without them
  2. Kafka, PostgreSQL (raw_nights), Prometheus metrics and the start

Urgent alerts (UC3) are NOT done here: only the alert-check service sends to `alerts`
(ADR 0002). alert-service waits for the raw_nights row that the store loop creates.

Kafka offsets are stored only after a message was handled (at least once).
Settings: environment variables, see README.md.
"""

import io
import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from jsonschema import Draft202012Validator
from prometheus_client import Counter, Gauge, Histogram, start_http_server

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "common"))
import fast_model as FM  # noqa: E402   services/common/fast_model.py (Aliénor)
import features as F  # noqa: E402

# ---------------------------------------------------------------- settings
env = os.environ.get
KAFKA = env("KAFKA_BOOTSTRAP", "localhost:9092")                     # kafka:29092 inside Docker
DATABASE_URL = env("DATABASE_URL", "postgresql://apnea_detector:dev_apnea_detector@localhost:5432/sleep_apnea")
USE_DB = env("USE_DB", "1") == "1"
MODEL_PATH = env("MODEL_PATH", str(ROOT / "models" / "model.joblib"))   # fallback, built into the image
MODEL_CHECK_S = float(env("MODEL_CHECK_S", "300"))                   # 0 = never look in model_versions
SCHEMA_DIR = Path(env("SCHEMA_DIR", str(ROOT / "kafka" / "schemas")))
DEFAULT_CARBON = {"mode": env("DEFAULT_CARBON_MODE", "low_carbon"),
                  "carbon_intensity": float(env("DEFAULT_CARBON_INTENSITY", "300")),
                  "region": None}
REGION = env("REGION") or None                                       # region of the node (AT / NO / PL)
DEMO_TIME = env("DEMO_TIME") or None                                 # e.g. 06:30, empty = real time
DEADLINE = env("DEADLINE", "08:00")
DEADLINE_MARGIN_MIN = int(env("DEADLINE_MARGIN_MIN", "120"))
NIGHT_START = env("NIGHT_START", "20:00")                             # nights start after this time
TZ = ZoneInfo(env("TZ_DEADLINE", "Europe/Vienna"))
CPU_WATTS = float(env("CPU_WATTS", "15"))

ACCURATE, FAST, PAUSE = "accurate", "fast", "pause"
SPO2_LEN, BREATH_LEN = 60, 240                                        # one minute: 1 Hz and 4 Hz

log = logging.getLogger("apnea-detector")


# ================================================================ 1. LOGIC (no Kafka, no database)

# ---------------------------------------------------------------- clock (demo)
class Clock:
    """Local time for the carbon rule.

    DEMO_TIME=06:30 -> the detector starts as if it were 06:30 (Vienna) and the
    clock runs on from there. Lets the demo show the night (pause) and the
    morning (fast model) at any time of the day. Empty = real time.
    """

    def __init__(self, demo_time=None):
        self.offset = timedelta(0)
        if demo_time:
            real = datetime.now(TZ)
            h, m = (int(x) for x in demo_time.split(":"))
            fake = real.replace(hour=h, minute=m, second=0, microsecond=0)
            self.offset = fake - real

    def now(self):
        return datetime.now(TZ) + self.offset


# ---------------------------------------------------------------- carbon rule (UC5)
def decide(mode, now):
    """carbon mode + local time -> ACCURATE, FAST or PAUSE.

    low_carbon                   -> accurate model
    high_carbon, 08:00 is far    -> pause (the minutes wait in Kafka)
    high_carbon, 08:00 is close  -> fast model (close = DEADLINE_MARGIN_MIN, default 2 h)
    high_carbon, 08:00 is over   -> fast model: the night is already late, waiting for
                                    tomorrow's deadline would make it later (until NIGHT_START)
    """
    if mode == "low_carbon":
        return ACCURATE
    h, m = (int(x) for x in DEADLINE.split(":"))
    deadline = now.replace(hour=h, minute=m, second=0, microsecond=0)
    nh, nm = (int(x) for x in NIGHT_START.split(":"))
    night_start = now.replace(hour=nh, minute=nm, second=0, microsecond=0)
    if deadline <= now < night_start:
        return FAST                                  # late night (after 08:00): finish it now
    if deadline <= now:
        deadline += timedelta(days=1)                # evening -> tomorrow 08:00
    return FAST if deadline - now <= timedelta(minutes=DEADLINE_MARGIN_MIN) else PAUSE


# ---------------------------------------------------------------- models
class Model:
    """A file from services/model-trainer: {"model", "features", "classes", "version", "metrics"}."""

    def __init__(self, bundle, kind):
        if list(bundle["features"]) != list(F.FEATURES):
            raise ValueError(f"{kind} model was trained on other features, train it again")
        self.kind, self.model, self.version = kind, bundle["model"], bundle.get("version")
        self.columns = [bundle["classes"][int(c)] for c in self.model.classes_]

    @classmethod
    def load(cls, path, kind):
        return cls(joblib.load(path), kind)

    @classmethod
    def from_bytes(cls, data, kind):
        """model_versions.artifact (the .joblib file written by model-trainer)."""
        return cls(joblib.load(io.BytesIO(bytes(data))), kind)

    def predict(self, row):
        """features of one minute -> (event, probability of that event).
        accurate: apnea / hypopnea / normal. fast: apnea_or_hypopnea / normal."""
        p = dict(zip(self.columns, self.model.predict_proba(F.to_vector(row).reshape(1, -1))[0]))
        if self.kind == FAST:
            p_event = 1.0 - p.get("normal", 0.0)
            return ("apnea_or_hypopnea", p_event) if p_event >= 0.5 else ("normal", 1.0 - p_event)
        event = max(p, key=lambda c: p[c])
        return event, p[event]


class RuleModel:
    """The fast model (ADR 0003): a rule without training, services/common/fast_model.py (Aliénor)."""

    kind, version = FAST, FM.VERSION

    def predict(self, row):
        return FM.predict(row)


def load_fast_model():
    """The fast model: the rule rule-v1 from services/common/fast_model.py (F1 0.832)."""
    return RuleModel()


# ---------------------------------------------------------------- analysis (UC2)
def to_array(values, length):
    """JSON list (null = drop-out) -> one FULL minute. The last minute of a night can be
    shorter: SpO2 is filled with NaN, breathing is mirrored (a flat line would look like an apnea)."""
    x = np.array([np.nan if v is None else v for v in values], np.float32)
    if len(x) >= length:
        return x[:length]
    if length == SPO2_LEN:
        return np.pad(x, (0, length - len(x)), constant_values=np.nan)
    return np.pad(np.nan_to_num(x), (0, length - len(x)), mode="symmetric")


class Analyzer:
    """One NightFeatures per night (the features need the last 5 minutes of the same night).
    Kafka key = patient_id, so all minutes of a night come to the same pod."""

    def __init__(self, accurate, fast=None, region=None):
        self.models = {ACCURATE: accurate, FAST: fast or accurate}
        self.region = region                         # region of the node (env REGION)
        self.nights = {}                             # night_id -> [NightFeatures, next minute, cpu s]

    def process(self, raw, action, carbon):
        """raw-signals message -> apnea-events message (None = minute already analysed).
        A pod that starts in the middle of a night begins with an empty history:
        the baselines are good again after 5 minutes."""
        night = self.nights.setdefault(raw["night_id"], [F.NightFeatures(), 0, 0.0])
        m = int(raw["minute"])
        if m < night[1]:
            return None                              # Kafka delivered it twice
        model = self.models[action]
        t0 = time.thread_time()
        row = night[0].add_minute(to_array(raw["spo2"], SPO2_LEN), to_array(raw["flow"], BREATH_LEN),
                                  to_array(raw["thorax"], BREATH_LEN), to_array(raw["abdomen"], BREATH_LEN))
        event, p = model.predict(row)
        night[1], night[2] = m + 1, night[2] + time.thread_time() - t0

        msg = {"patient_id": raw["patient_id"], "night_id": raw["night_id"], "minute": m,
               "event": event, "probability": round(float(p), 3),
               "model": model.kind, "model_version": model.version,
               "carbon_mode": "low_carbon" if action == ACCURATE else "high_carbon",
               "region": self.region or carbon.get("region"), "is_last": bool(raw["is_last"]),
               "sent_at": datetime.now(timezone.utc).isoformat()}
        if raw["is_last"]:
            # energy of the whole night: CPU seconds x CPU_WATTS (estimate), CO2 with the
            # carbon intensity of carbon-signal. CodeCarbon cannot measure millisecond steps.
            kwh = night[2] * CPU_WATTS / 3.6e6
            msg["kwh"] = round(kwh, 9)
            msg["gco2"] = round(kwh * float(carbon.get("carbon_intensity") or 0.0), 6)
            del self.nights[raw["night_id"]]
        return msg


def encode(message):
    return json.dumps(message, separators=(",", ":")).encode()


# ================================================================ 2. KAFKA, DATABASE, METRICS
# confluent_kafka and psycopg are imported inside the functions, so the logic above
# (and its tests) also works where they are not installed.

# Prometheus metrics on :METRICS_PORT/metrics (UC6)
MINUTES = Counter("detector_minutes_total", "analysed minutes", ["model", "event"])
PAUSED = Gauge("detector_paused", "1 while the analysis waits for low carbon")
CARBON = Gauge("detector_carbon_intensity", "gCO2/kWh of the newest carbon-signal")
GCO2 = Counter("detector_gco2_total", "gCO2 of the analysis (estimate)")
MODEL_SWAPS = Counter("detector_model_swaps_total", "new approved models taken from model_versions")
CONFIDENCE = Histogram("detector_confidence", "probability of the predicted event per minute (UC6 A1)",
                       ["model"], buckets=(0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0))

stop = threading.Event()
carbon = dict(DEFAULT_CARBON)            # newest carbon-signal, written by carbon_loop
carbon_known = threading.Event()         # set once we know the carbon mode of right now
RAW_SCHEMA = Draft202012Validator(json.loads((SCHEMA_DIR / "raw-signals-value.schema.json").read_text()))


# ---------------------------------------------------------------- table raw_nights
class RawNights:
    """Table raw_nights (db/init/02_raw_nights.sql), written only by the apnea-detector.

    Written by the store loop, which is never paused:
      * the row is created at the FIRST minute, as early as possible,
        because alerts.night_id points to raw_nights (alert-service waits for it),
      * then every minute is added, so the night is complete even while the
        analysis waits for low carbon.
    """

    SIGNALS = {"spo2": 60, "flow": 240, "thorax": 240, "abdomen": 240}   # values per minute

    def __init__(self, url):
        import psycopg
        self.conn = psycopg.connect(url)
        self.known = set()                  # nights whose row exists already

    def ensure_night(self, night_id, patient_id, source):
        if night_id in self.known:
            return
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO raw_nights (night_id, patient_id, source, spo2, flow, thorax, abdomen) "
                "VALUES (%s, %s, %s, '[]', '[]', '[]', '[]') ON CONFLICT (night_id) DO NOTHING",
                (night_id, patient_id, source))
        self.known.add(night_id)

    def append_minute(self, raw):
        """Add one minute. A minute that is already saved is skipped (Kafka can deliver
        twice); missing minutes before it are saved as null, so minute k stays at index k*60."""
        with self.conn.transaction():
            row = self.conn.execute("SELECT jsonb_array_length(spo2) FROM raw_nights "
                                    "WHERE night_id = %s FOR UPDATE", (raw["night_id"],)).fetchone()
            if row is None:                 # ensure_night() always runs first
                raise RuntimeError(f"night {raw['night_id']} is not in raw_nights")
            gap = int(raw["minute"]) - row[0] // self.SIGNALS["spo2"]
            if gap < 0:
                return False
            # fixed SQL text (psycopg wants a literal string), same column order as SIGNALS
            self.conn.execute(
                "UPDATE raw_nights SET spo2 = spo2 || %s::jsonb, flow = flow || %s::jsonb, "
                "thorax = thorax || %s::jsonb, abdomen = abdomen || %s::jsonb WHERE night_id = %s",
                [json.dumps([None] * (gap * n) + list(raw[s])) for s, n in self.SIGNALS.items()]
                + [raw["night_id"]])
        return True


# ---------------------------------------------------------------- Kafka helpers
def consumer(group, **extra):
    from confluent_kafka import Consumer
    return Consumer({"bootstrap.servers": KAFKA, "group.id": group,
                     "auto.offset.reset": "earliest",        # a new group reads the nights that wait
                     "enable.auto.offset.store": False,      # offset stored after the work is done
                     **extra})


def payload(msg):
    """Bytes of a Kafka message (msg.value() is None for an empty message)."""
    value = msg.value()
    if value is None:
        raise ValueError("empty message")
    return value


def read_raw(msg):
    """Kafka message -> valid raw-signals dict, or None (logged and skipped)."""
    try:
        raw = json.loads(payload(msg))
        RAW_SCHEMA.validate(raw)
        return raw
    except Exception as e:  # noqa: BLE001  one bad message must not stop the detector
        log.error("bad raw-signals message at offset %s: %s", msg.offset(), str(e)[:200])
        return None


# ---------------------------------------------------------------- store loop (raw_nights)
def store_loop(db):
    """Saves every minute in raw_nights, also while the analysis is paused."""
    c = consumer("apnea-raw-store")
    c.subscribe(["raw-signals"])
    while not stop.is_set():
        msg = c.poll(1.0)
        if msg is None or msg.error():
            continue
        raw = read_raw(msg)
        if raw:
            store_minute(raw, db)
        c.store_offsets(msg)
    c.close()


def store_minute(raw, db):
    """1. raw_nights row at the first minute (FK of alerts)  2. add the minute."""
    try:
        db.ensure_night(raw["night_id"], raw["patient_id"], raw["source"])
        db.append_minute(raw)
    except Exception:  # noqa: BLE001  a database error must not stop the loop
        log.exception("saving minute %s of %s", raw["minute"], raw["night_id"])


# ---------------------------------------------------------------- carbon-signal loop (UC5)
def carbon_loop():
    """Start at the newest carbon-signal message (= the mode right now), then follow the topic."""
    from confluent_kafka import OFFSET_END, TopicPartition
    c = consumer("apnea-detector-carbon", **{"enable.auto.commit": False})
    parts = []
    for p in c.list_topics("carbon-signal", timeout=10).topics["carbon-signal"].partitions:
        low, high = c.get_watermark_offsets(TopicPartition("carbon-signal", p), timeout=10) or (0, 0)
        parts.append(TopicPartition("carbon-signal", p, high - 1 if high > low else OFFSET_END))
    if all(tp.offset == OFFSET_END for tp in parts):
        carbon_known.set()                   # topic empty: DEFAULT_CARBON_MODE until the first message
    c.assign(parts)
    while not stop.is_set():
        msg = c.poll(1.0)
        if msg is None or msg.error():
            continue
        try:
            sig = json.loads(payload(msg))
            missing = {"mode", "carbon_intensity", "region"} - set(sig)
            if missing:
                raise KeyError(f"missing {sorted(missing)}")
        except Exception:  # noqa: BLE001
            log.error("bad carbon-signal message: %r", (msg.value() or b"")[:200])
            continue
        carbon.update(mode=sig["mode"], carbon_intensity=sig["carbon_intensity"], region=sig["region"])
        carbon_known.set()
        CARBON.set(sig["carbon_intensity"])
        log.info("carbon mode %s (%s, %.0f g/kWh)", sig["mode"], sig["region"], sig["carbon_intensity"])
    c.close()


# ---------------------------------------------------------------- analysis loop (UC2)
def analysis_loop(producer, analyzer, clock):
    from confluent_kafka import TopicPartition
    carbon_known.wait(30)                    # never analyse before we know the carbon mode
    c = consumer("apnea-detector")
    c.subscribe(["raw-signals"])
    paused = False
    while not stop.is_set():
        action = decide(carbon["mode"], clock.now())
        if action == PAUSE:
            if not paused:
                log.info("high carbon and %s is far: analysis paused", DEADLINE)
            c.pause(c.assignment())          # every loop, so also new partitions after a rebalance
        elif paused:
            c.resume(c.assignment())
            log.info("analysis resumed with the %s model", action)
        paused = action == PAUSE
        PAUSED.set(paused)

        msg = c.poll(1.0)                    # keeps the consumer in the group while paused
        if msg is None or msg.error():
            continue
        if paused:
            # from a partition assigned during this poll: put it back for later
            topic, part, offset = msg.topic(), msg.partition(), msg.offset()
            if topic is not None and part is not None and offset is not None:
                c.seek(TopicPartition(topic, part, offset))
            c.pause(c.assignment())
            continue
        raw = read_raw(msg)
        out = analyzer.process(raw, action, carbon) if raw else None
        if raw and out:
            producer.produce("apnea-events", key=raw["patient_id"], value=encode(out))
            producer.poll(0)
            MINUTES.labels(out["model"], out["event"]).inc()
            CONFIDENCE.labels(out["model"]).observe(out["probability"])
            if out["is_last"]:
                GCO2.inc(out["gco2"])
                log.info("night %s done (%d minutes)", raw["night_id"], out["minute"] + 1)
        c.store_offsets(msg)
    producer.flush(10)
    c.close()


# ---------------------------------------------------------------- model loop (UC7 -> UC2)
NEWEST_APPROVED_SQL = ("SELECT version, artifact FROM model_versions "
                       "WHERE model = 'accurate' AND status = 'approved' AND artifact IS NOT NULL "
                       "ORDER BY trained_at DESC LIMIT 1")


def newest_approved(conn, known):
    """Newest approved accurate Model from model_versions, or None if there is none or it is `known`."""
    row = conn.execute(NEWEST_APPROVED_SQL).fetchone()
    if row is None or row[0] == known:
        return None
    return Model.from_bytes(row[1], ACCURATE)


def swap_model(analyzer, conn):
    """Use the newest approved model for the next minutes. A bad model or a DB error keeps the old one."""
    try:
        new = newest_approved(conn, analyzer.models[ACCURATE].version)
    except Exception:  # noqa: BLE001
        log.exception("model_versions check failed, keeping %s", analyzer.models[ACCURATE].version)
        return False
    if new is None:
        return False
    log.info("new approved model %s (was %s)", new.version, analyzer.models[ACCURATE].version)
    analyzer.models[ACCURATE] = new
    MODEL_SWAPS.inc()
    return True


def model_loop(analyzer, url):
    import psycopg
    while not stop.is_set():
        try:
            with psycopg.connect(url, autocommit=True) as conn:
                swap_model(analyzer, conn)
        except Exception:  # noqa: BLE001  database down: try again later
            log.exception("model_versions not reachable")
        stop.wait(MODEL_CHECK_S)


# ---------------------------------------------------------------- start
def main():
    from confluent_kafka import Producer
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    start_http_server(int(env("METRICS_PORT", "8000")))
    accurate = Model.load(MODEL_PATH, ACCURATE)
    fast = load_fast_model()
    clock = Clock(DEMO_TIME)
    log.info("models: accurate %s, fast %s; local time %s%s", accurate.version, fast.version,
             clock.now().strftime("%H:%M"), " (DEMO_TIME)" if DEMO_TIME else "")

    producer = Producer({"bootstrap.servers": KAFKA, "linger.ms": 5, "enable.idempotence": True})
    analyzer = Analyzer(accurate, fast, REGION)
    failed = threading.Event()

    def run(target, *args):
        """If one loop crashes, stop the whole pod so Kubernetes restarts it."""
        def wrapper():
            try:
                target(*args)
            except Exception:  # noqa: BLE001
                log.exception("%s crashed", target.__name__)
                failed.set()
                stop.set()
        return threading.Thread(target=wrapper, name=target.__name__)

    threads = [run(carbon_loop), run(analysis_loop, producer, analyzer, clock)]
    if USE_DB:
        threads.append(run(store_loop, RawNights(DATABASE_URL)))
    if USE_DB and MODEL_CHECK_S > 0:
        threads.append(run(model_loop, analyzer, DATABASE_URL))
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    sys.exit(1 if failed.is_set() else 0)


if __name__ == "__main__":
    main()
