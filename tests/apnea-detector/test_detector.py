"""apnea-detector tests in one file: carbon rule with the demo clock, analysis,
the store loop, and raw_nights with a real PostgreSQL (optional). No Kafka needed.
Urgent alerts are tested in tests/alert-check (only alert-check sends them, ADR 0002)."""

import io
import json
import os
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import joblib
import numpy as np
import pytest
from jsonschema import Draft202012Validator
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "apnea-detector"))
sys.path.insert(0, str(ROOT / "services" / "common"))

import detector as D  # noqa: E402
import features as F  # noqa: E402


# ---------------------------------------------------------------- helpers: fake model, fake nights
def fake_bundle(version="test"):
    """A real sklearn model with the real FEATURES, trained on random rows."""
    X = np.random.default_rng(0).normal(size=(90, len(F.FEATURES)))
    return {"model": LogisticRegression(max_iter=500).fit(X, np.repeat([0, 1, 2], 30)),
            "features": list(F.FEATURES), "classes": ["normal", "apnea", "hypopnea"],
            "version": version, "metrics": {}}


def raw_minute(minute, is_last=False, spo2=96.0, amp=1.0, night_id="ucddb013", patient_id="P03",
               seconds=60):
    t = (np.arange(240) / 4)[: seconds * 4]
    br = (amp * np.sin(2 * np.pi * 0.25 * t)).round(3).tolist()
    return {"patient_id": patient_id, "night_id": night_id, "source": "ucddb",
            "minute": minute, "is_last": is_last, "sent_at": "2026-11-20T22:08:00+00:00",
            "spo2": [spo2] * seconds, "flow": br, "thorax": br, "abdomen": br}


def raw_night(minutes=12, apnea_at=(6, 7)):
    return [raw_minute(m, is_last=m == minutes - 1, spo2=88.0 if m in apnea_at else 96.0,
                       amp=0.05 if m in apnea_at else 1.0) for m in range(minutes)]


@pytest.fixture
def errors():
    """errors(topic, message) -> list of schema errors (empty = valid)."""
    def check(topic, message):
        schema = json.loads((ROOT / "kafka" / "schemas" / f"{topic}-value.schema.json").read_text())
        return [e.message for e in Draft202012Validator(schema).iter_errors(message)]
    return check


@pytest.fixture
def analyzer():
    return D.Analyzer(D.Model(fake_bundle("accurate-test"), D.ACCURATE),
                      D.Model(fake_bundle("fast-test"), D.FAST))


VIE = ZoneInfo("Europe/Vienna")
LOW = {"mode": "low_carbon", "carbon_intensity": 35.0, "region": "NO"}
HIGH = {"mode": "high_carbon", "carbon_intensity": 420.0, "region": "PL"}


def at(h, m=0):
    return datetime(2026, 11, 21, h, m, tzinfo=VIE)


# ---------------------------------------------------------------- no alerts in the detector
def test_detector_sends_no_alerts():
    """ADR 0002: one alert path only, alert-check. The detector has no alert code any more."""
    assert not hasattr(D, "alert_for") and not hasattr(D, "alert_loop")


# ---------------------------------------------------------------- carbon rule
def test_low_carbon_always_accurate():
    assert D.decide("low_carbon", at(23)) == D.ACCURATE


def test_high_carbon_pause_at_night_fast_in_the_morning():
    assert D.decide("high_carbon", at(23)) == D.PAUSE
    assert D.decide("high_carbon", at(5, 59)) == D.PAUSE
    assert D.decide("high_carbon", at(6, 0)) == D.FAST
    assert D.decide("high_carbon", at(7, 55)) == D.FAST


def test_high_carbon_after_the_deadline_finishes_late_nights_now():
    assert D.decide("high_carbon", at(8, 30)) == D.FAST         # late night: do not wait for tomorrow
    assert D.decide("high_carbon", at(19, 59)) == D.FAST
    assert D.decide("high_carbon", at(20, 0)) == D.PAUSE        # new night: 08:00 tomorrow is far


def test_demo_clock():
    clock = D.Clock("06:30")
    now = clock.now()
    assert (now.hour, now.minute) == (6, 30)
    assert D.decide("high_carbon", now) == D.FAST
    assert D.decide("high_carbon", D.Clock("23:00").now()) == D.PAUSE
    real = D.Clock(None).now()
    assert abs(real - datetime.now(VIE)) < timedelta(seconds=1)


# ---------------------------------------------------------------- analysis
def test_one_valid_message_per_minute(analyzer, errors):
    out = [analyzer.process(r, D.ACCURATE, LOW) for r in raw_night(12)]
    assert [m["minute"] for m in out] == list(range(12))
    assert all(errors("apnea-events", m) == [] for m in out)
    assert {m["event"] for m in out} <= {"normal", "apnea", "hypopnea"}
    assert out[0]["model"] == "accurate" and out[0]["region"] == "NO"
    assert "kwh" not in out[0]                                  # energy only on the last minute
    assert out[-1]["kwh"] > 0 and out[-1]["gco2"] > 0
    assert analyzer.nights == {}                                # finished night is forgotten


def test_fast_model(analyzer, errors):
    out = [analyzer.process(r, D.FAST, HIGH) for r in raw_night(12)]
    assert {m["event"] for m in out} <= {"normal", "apnea_or_hypopnea"}
    assert all(m["model"] == "fast" and m["carbon_mode"] == "high_carbon" for m in out)
    assert all(errors("apnea-events", m) == [] for m in out)


def test_duplicate_minute_is_skipped(analyzer):
    night = raw_night(5)
    analyzer.process(night[0], D.ACCURATE, LOW)
    assert analyzer.process(night[0], D.ACCURATE, LOW) is None


def test_short_last_minute(analyzer, errors):
    for r in raw_night(3)[:-1]:
        analyzer.process(r, D.ACCURATE, LOW)
    out = analyzer.process(raw_minute(2, is_last=True, seconds=17), D.ACCURATE, LOW)
    assert out["is_last"] and errors("apnea-events", out) == []
    b = D.to_array([1.0, -1.0] * 10, 240)
    assert len(b) == 240 and b.min() == -1.0                    # amplitude kept, not flat


def test_wrong_features_are_refused():
    b = fake_bundle()
    b["features"] = b["features"][::-1]
    with pytest.raises(ValueError):
        D.Model(b, D.ACCURATE)


def test_fast_model_is_the_rule(monkeypatch):
    fast = D.load_fast_model()
    assert fast.kind == D.FAST and fast.version == D.FM.VERSION == "rule-v1"
    monkeypatch.setattr(D.FM, "predict", lambda row: ("apnea_or_hypopnea", 0.8))
    a = D.Analyzer(D.Model(fake_bundle(), D.ACCURATE), fast)
    msg = a.process(raw_minute(0), D.FAST, HIGH)
    assert (msg["model"], msg["event"], msg["model_version"]) == ("fast", "apnea_or_hypopnea", "rule-v1")


def test_without_fast_model_accurate_is_used():
    a = D.Analyzer(D.Model(fake_bundle(), D.ACCURATE))
    assert a.process(raw_minute(0), D.FAST, HIGH)["model"] == "accurate"


# ---------------------------------------------------------------- store loop (fake database)
class Log:
    def __init__(self):
        self.steps = []

    def ensure_night(self, *a):
        self.steps.append("row")

    def append_minute(self, raw):
        self.steps.append("minute")


def test_row_first_then_minute():
    """alerts.night_id points to raw_nights: the row is created before the minute is added."""
    log = Log()
    D.store_minute(raw_minute(8, spo2=76.0, patient_id="P05"), log)
    assert log.steps == ["row", "minute"]


def test_store_loop_survives_db_down():
    class Down(Log):
        def ensure_night(self, *a):
            raise ConnectionError

    log = Down()
    D.store_minute(raw_minute(1), log)          # logged, no exception
    assert log.steps == []


# ---------------------------------------------------------------- model loop (fake database)
class ModelDB:
    """Answers NEWEST_APPROVED_SQL with one row (version, .joblib bytes) or None."""
    def __init__(self, row=None, fail=False):
        self.row, self.fail = row, fail

    def execute(self, sql):
        if self.fail:
            raise ConnectionError
        assert "status = 'approved'" in sql
        return self

    def fetchone(self):
        return self.row


def joblib_bytes(bundle):
    buf = io.BytesIO()
    joblib.dump(bundle, buf)
    return buf.getvalue()


def test_new_approved_model_is_used():
    """UC7 -> UC2: the model the trainer approved replaces the one built into the image."""
    a = D.Analyzer(D.Model(fake_bundle("accurate-v1"), D.ACCURATE))
    db = ModelDB(("accurate-v2", joblib_bytes(fake_bundle("accurate-v2"))))
    assert D.swap_model(a, db)
    assert a.process(raw_minute(0), D.ACCURATE, LOW)["model_version"] == "accurate-v2"


def test_same_version_or_db_down_keeps_the_model():
    a = D.Analyzer(D.Model(fake_bundle("accurate-v2"), D.ACCURATE))
    assert not D.swap_model(a, ModelDB(("accurate-v2", b"not read")))
    assert not D.swap_model(a, ModelDB(None))
    assert not D.swap_model(a, ModelDB(fail=True))
    assert a.models[D.ACCURATE].version == "accurate-v2"


def test_model_with_other_features_is_refused():
    bad = fake_bundle("accurate-v3")
    bad["features"] = bad["features"][::-1]
    a = D.Analyzer(D.Model(fake_bundle("accurate-v2"), D.ACCURATE))
    assert not D.swap_model(a, ModelDB(("accurate-v3", joblib_bytes(bad))))
    assert a.models[D.ACCURATE].version == "accurate-v2"


# ---------------------------------------------------------------- raw_nights (real PostgreSQL)
URL = os.environ.get("APNEA_TEST_DB")


@pytest.mark.skipif(not URL, reason="set APNEA_TEST_DB (docker compose up -d postgres) to run")
def test_raw_nights_minute_by_minute():
    db, night = D.RawNights(URL), f"test-{uuid.uuid4().hex[:8]}"   # apnea_detector may not DELETE
    db.ensure_night(night, "P01", "ucddb")
    assert db.append_minute(raw_minute(0, night_id=night, patient_id="P01"))
    assert not db.append_minute(raw_minute(0, night_id=night, patient_id="P01"))  # duplicate
    assert db.append_minute(raw_minute(2, night_id=night, patient_id="P01"))      # minute 1 missing
    spo2 = db.conn.execute("SELECT spo2 FROM raw_nights WHERE night_id = %s", (night,)).fetchone()[0]
    assert len(spo2) == 180 and spo2[60] is None and spo2[120] == 96.0


def test_raw_nights_update_has_the_order_of_signals():
    """append_minute writes a fixed UPDATE text: its columns must keep the order of SIGNALS."""
    import inspect
    assert list(D.RawNights.SIGNALS) == ["spo2", "flow", "thorax", "abdomen"]
    src = inspect.getsource(D.RawNights.append_minute)
    pos = [src.index(f"{s} = {s} || %s::jsonb") for s in D.RawNights.SIGNALS]
    assert pos == sorted(pos)


def test_empty_kafka_message_is_skipped():
    """msg.value() is None for an empty message: read_raw logs it and returns None."""
    class Empty:
        def value(self):
            return None

        def offset(self):
            return 7

    with pytest.raises(ValueError):
        D.payload(Empty())
    assert D.read_raw(Empty()) is None
