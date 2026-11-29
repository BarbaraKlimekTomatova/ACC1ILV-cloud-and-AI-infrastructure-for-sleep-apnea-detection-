"""doctor-dashboard tests: sorting, decision rows, SpO2 per minute, and (optional) the queries and
the decision INSERT against a real PostgreSQL with db/init/ (DASHBOARD_TEST_DB, as DB user
doctor_dashboard). No Streamlit needed for the logic."""

import os
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "doctor-dashboard"))

import dashboard as D  # noqa: E402


# ---------------------------------------------------------------- patient list (UC4 step 4)
def test_most_severe_first_and_marks():
    rows = [{"label": "P1", "severity": "mild", "ahi": 9.0, "alerts": 0, "decision": "approve"},
            {"label": "P2", "severity": "severe", "ahi": 40.0, "alerts": 3, "decision": None},
            {"label": "P3", "severity": "severe", "ahi": 60.0, "alerts": 0, "decision": None},
            {"label": "P4", "severity": "normal", "ahi": 2.0, "alerts": 0, "decision": None}]
    out = D.sort_patients(rows)
    assert [r["label"] for r in out] == ["P3", "P2", "P1", "P4"]
    assert out[1]["has_alerts"] and out[1]["to_review"] and not out[2]["to_review"]


def test_corrected_severity_wins():
    rows = [{"label": "P1", "severity": "normal", "ahi": 4.0, "decision": "correct",
             "corrected_severity": "moderate"},
            {"label": "P2", "severity": "mild", "ahi": 10.0, "decision": None}]
    out = D.sort_patients(rows)
    assert out[0]["label"] == "P1" and out[0]["final_severity"] == "moderate"


# ---------------------------------------------------------------- decision (UC4 steps 17-20)
def test_approve_has_no_severity():
    row = D.decision_row(7, " Dr. A ", "approve", "severe", "  ")
    assert row == {"result_id": 7, "doctor": "Dr. A", "action": "approve",
                   "corrected_severity": None, "comment": None}


def test_correct_needs_a_severity_and_a_doctor():
    assert D.decision_row(7, "Dr. A", "correct", "mild", "short night")["corrected_severity"] == "mild"
    with pytest.raises(ValueError):
        D.decision_row(7, "Dr. A", "correct", None)
    with pytest.raises(ValueError):
        D.decision_row(7, "", "approve")
    with pytest.raises(ValueError):
        D.decision_row(7, "Dr. A", "delete")


# ---------------------------------------------------------------- patient card (UC4 report)
def test_patient_card_shows_every_field_and_dashes_for_missing():
    card = dict(D.patient_card({"label": "Patient 02", "source_record": "ucddb017", "age": 52, "sex": "M",
                                "bmi": 28.94, "diagnosis": "Suspected OSA", "comorbidities": "Hypertension",
                                "medications": "Ramipril 5 mg", "notes": " "}))
    assert card["Sex"] == "male" and card["BMI"] == "28.9" and card["Age"] == "52"
    assert card["Notes"] == "–" and card["Recording"] == "PhysioNet UCDDB, record ucddb017"
    assert list(card) == ["Patient", "Age", "Sex", "BMI", "Diagnosis", "Comorbidities", "Medications",
                          "Notes", "Recording"]
    assert all(v == "–" for v in dict(D.patient_card({})).values())


def test_co2_text_uses_mg_for_one_night():
    assert D.co2_text(0.0023) == "2.3 mg" and D.co2_text(None) == "0.0 mg" and D.co2_text(1.5) == "1.50 g"


# ---------------------------------------------------------------- SpO2 chart (UC4 step 15)
def test_spo2_lowest_valid_value_per_minute():
    spo2 = [96.0] * 60 + [95.0, None, 40.0, 78.0] + [97.0] * 56 + [None] * 60
    assert D.spo2_per_minute(spo2) == [96.0, 78.0, None]       # 40 % = artefact, a drop-out minute = None
    assert D.spo2_per_minute([]) == []


# ---------------------------------------------------------------- real PostgreSQL (optional)
URL = os.environ.get("DASHBOARD_TEST_DB")


@pytest.mark.skipif(not URL, reason="set DASHBOARD_TEST_DB to a database made with db/init/")
def test_list_report_and_decision_on_postgres():
    import psycopg
    admin = os.environ.get("DASHBOARD_TEST_ADMIN_DB", URL)
    night = f"test-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin, autocommit=True) as conn:            # rows the other services write
        patient = conn.execute("SELECT patient_id FROM patients LIMIT 1").fetchone()[0]
        conn.execute("INSERT INTO raw_nights (night_id, patient_id, spo2, flow, thorax, abdomen) "
                     "VALUES (%s, %s, %s, '[]', '[]', '[]')", (night, patient, "[" + ",".join(["95"] * 120) + "]"))
        result_id = conn.execute("INSERT INTO results (night_id, ahi, severity, model, model_version) "
                                 "VALUES (%s, 99.0, 'severe', 'fast', 'rule-v1') RETURNING result_id",
                                 (night,)).fetchone()[0]
    db = D.Database(URL)
    top = db.patients()[0]
    assert top["night_id"] == night and top["to_review"]
    rep = db.report(result_id)
    assert rep["spo2"] == [95, 95] and rep["result"]["severity"] == "severe"
    assert rep["patient"]["label"] and rep["patient"]["source_record"]      # 09_insert_demo_patients.sql
    decision_id = db.save(D.decision_row(result_id, "Dr. Test", "correct", "moderate"))
    assert decision_id > 0
    assert [r for r in db.patients() if r["night_id"] == night][0]["final_severity"] == "moderate"


# ---------------------------------------------------------------- page written for people
def test_greeting_and_worklist_groups():
    assert D.greeting(8) == "Good morning" and D.greeting(14) == "Good afternoon" and D.greeting(21) == "Good evening"
    rows = D.sort_patients([{"label": "A", "severity": "severe", "ahi": 50, "alerts": 0, "decision": None},
                            {"label": "B", "severity": "mild", "ahi": 9, "alerts": 2, "decision": None},
                            {"label": "C", "severity": "mild", "ahi": 8, "alerts": 0, "decision": None},
                            {"label": "D", "severity": "severe", "ahi": 40, "alerts": 5, "decision": "approve"}])
    groups = D.worklist_groups(rows)
    assert [r["label"] for r in groups["Please look today"]] == ["A", "B"]
    assert [r["label"] for r in groups["Waiting for you"]] == ["C"]
    assert [r["label"] for r in groups["Already reviewed"]] == ["D"]


def test_patient_story_and_night_story():
    assert D.patient_story({"age": 52, "sex": "M", "bmi": 28.9, "diagnosis": "witnessed pauses"}) == \
        "52-year-old man · BMI 29 · referred for: witnessed pauses"
    assert D.patient_story({}) == "Patient"
    story = D.night_story({"ahi": 53.9}, {"lowest": 61.0}, [{"minute": 1}, {"minute": 2}])
    assert "about 54 times every hour" in story and "61 %" in story and "2 alert minutes" in story


def test_spo2_stats_and_trend():
    stats = D.spo2_stats([95.0, 85.0, None, 40.0, 75.0, 95.0])     # 40 % = artefact, None = drop-out
    assert stats["lowest"] == 75.0 and stats["below_90"] == 0.5 and stats["mean"] == 87.5
    assert D.spo2_stats([])["lowest"] is None
    assert D.trend_text([{"ahi": 40}]) == "first test"
    assert D.trend_text([{"ahi": 40}, {"ahi": 50}]) == "worse"
    assert D.trend_text([{"ahi": 50}, {"ahi": 41}]) == "better"
    assert D.trend_text([{"ahi": 50}, {"ahi": 51}]) == "stable"


def test_carbon_now_from_the_log():
    log = [{"action": "scale", "region": "AT", "carbon_intensity": None, "at": "t3"},
           {"action": "pause", "region": "AT", "carbon_intensity": 362.0, "at": "t2"},
           {"action": "move", "region": "AT", "carbon_intensity": 362.0, "at": "t2"},
           {"action": "resume", "region": "NO", "carbon_intensity": 31.0, "at": "t1"}]
    assert D.carbon_now(log) == {"mode": "high carbon", "region": "AT", "intensity": 362.0, "at": "t3"}
    assert D.carbon_now([])["mode"] is None


def test_alerts_energy_and_model_text():
    from datetime import datetime
    rows = D.alert_rows([{"minute": 135, "spo2_min": 61.4, "latency_s": 1.23},
                         {"minute": 5, "spo2_min": 78.0, "latency_s": 7.0},
                         {"minute": 6, "spo2_min": 79.0}])
    assert rows[0] == {"time in the night": "2:15 h", "lowest SpO₂": "61 %", "reached you after": "1.2 s",
                       "within 5 s": "✓"}
    assert rows[1]["within 5 s"] == "✗ late" and rows[2]["reached you after"] == "–"
    assert D.energy_text(0.0000123) == "12.3 mWh" and D.energy_text(None) == "–" and D.energy_text(0.002) == "2.00 Wh"
    assert D.model_text({"model": "accurate", "model_version": "accurate-v1"},
                        {"f1": 0.906, "trained_at": datetime(2026, 11, 29)}) == \
        "accurate accurate-v1 (F1 0.91, trained 29 Nov 2026)"
    assert D.model_text({"model": "fast", "model_version": "rule-v1"}, {}) == "fast rule-v1"


# ---------------------------------------------------------------- signals (points 3-5)
def test_recording_info_breathing_and_minute_slice():
    info = D.recording_info([95.0] * 3000 + [None] * 600, received="r")
    assert info == {"hours": 1.0, "missing": 600 / 3600, "received": "r"}
    assert D.recording_info([])["hours"] == 0 and D.recording_info([])["missing"] is None
    flow = [0.0, 1.0] * 120 + [0.2, 0.3] * 120 + [None] * 240         # 3 minutes at 4 Hz
    assert D.breathing_per_minute(flow) == [1.0, pytest.approx(0.1), None]
    sig = {"spo2": list(range(180)), "flow": list(range(720)), "thorax": [], "abdomen": None}
    one = D.minute_slice(sig, 1)
    assert one["spo2"] == list(range(60, 120)) and one["flow"] == list(range(240, 480))
    assert one["thorax"] == [] and one["abdomen"] == []
    assert D.default_minute([{"minute": 7}], [90, 80]) == 7
    assert D.default_minute([], [95, None, 82, 90]) == 2 and D.default_minute([], []) == 0
