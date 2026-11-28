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


# ---------------------------------------------------------------- decision (UC4 steps 15-18)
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


# ---------------------------------------------------------------- SpO2 chart (UC4 step 13)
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
    decision_id = db.save(D.decision_row(result_id, "Dr. Test", "correct", "moderate"))
    assert decision_id > 0
    assert [r for r in db.patients() if r["night_id"] == night][0]["final_severity"] == "moderate"
