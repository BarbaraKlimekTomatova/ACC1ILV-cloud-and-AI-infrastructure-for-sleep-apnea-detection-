"""doctor-dashboard (UC4, UC3). Owner: Barbara.

    streamlit run services/doctor-dashboard/dashboard.py

The doctor's view, as in the UC4 sequence diagram (diagrams/sequences/A_UC4-review-a-result.md).
Everything comes from PostgreSQL, there is no Kafka here:
  1. patient list: the newest result of every patient, most severe first, nights with alerts
     or without a decision are marked
  2. report of one night: AHI, severity, model, LLM summary, SpO2 chart with the alert minutes,
     AHI trend of the patient's earlier nights
  3. the doctor approves or corrects the severity -> one new row in decisions (audit log,
     INSERT only as DB user doctor_dashboard, ADR 0007); old rows are never changed

The file has two halves:
  1. the logic (sorting, decision rows, SpO2 per minute): no Streamlit, no database,
     so the tests run without them
  2. PostgreSQL and the Streamlit page
"""

import math
import os

# ---------------------------------------------------------------- settings
env = os.environ.get
DATABASE_URL = env("DATABASE_URL", "postgresql://doctor_dashboard:dev_doctor_dashboard@localhost:5432/sleep_apnea")
DOCTOR = env("DOCTOR", "Dr. Demo")                      # default name in the decision form
SEVERITIES = ("normal", "mild", "moderate", "severe")


# ================================================================ 1. LOGIC (no Streamlit, no database)

def severity_rank(severity):
    """severe = 3 ... normal = 0; unknown = -1 (shown last)."""
    return SEVERITIES.index(severity) if severity in SEVERITIES else -1


def final_severity(row):
    """The doctor's severity if the result was corrected, else the one of ahi-triage."""
    if row.get("decision") == "correct" and row.get("corrected_severity"):
        return row["corrected_severity"]
    return row.get("severity")


def sort_patients(rows):
    """UC4 step 4: most severe first, then the highest AHI. Marks what still needs the doctor."""
    out = []
    for r in rows:
        r = dict(r)
        r["final_severity"] = final_severity(r)
        r["to_review"] = r.get("decision") is None
        r["has_alerts"] = (r.get("alerts") or 0) > 0
        out.append(r)
    return sorted(out, key=lambda r: (-severity_rank(r["final_severity"]), -(r.get("ahi") or 0)))


def decision_row(result_id, doctor, action, corrected_severity=None, comment=None):
    """One row for the table decisions, with the same rules as db/init/06_decisions.sql:
    'correct' must have a corrected_severity, 'approve' must not have one."""
    doctor = (doctor or "").strip()
    if not doctor:
        raise ValueError("the doctor's name is missing")
    if action == "approve":
        corrected_severity = None
    elif action == "correct":
        if corrected_severity not in SEVERITIES:
            raise ValueError("a correction needs the new severity")
    else:
        raise ValueError(f"unknown action {action!r}")
    return {"result_id": int(result_id), "doctor": doctor, "action": action,
            "corrected_severity": corrected_severity, "comment": (comment or "").strip() or None}


def spo2_per_minute(spo2, per_minute=60, low_limit=50):
    """raw_nights.spo2 (one value per second, null = drop-out) -> lowest valid value per minute,
    so the chart of an 8 h night has 480 points. Values < 50 % are sensor artefacts."""
    out = []
    for m in range(0, len(spo2 or []), per_minute):
        ok = [v for v in spo2[m:m + per_minute]
              if v is not None and not (isinstance(v, float) and math.isnan(v)) and low_limit <= v <= 100]
        out.append(min(ok) if ok else None)
    return out


# ================================================================ 2. DATABASE AND PAGE

LIST_SQL = """
SELECT DISTINCT ON (p.patient_id)
       p.patient_id, p.label, r.result_id, r.night_id, r.ahi, r.severity, r.model, r.created_at,
       (SELECT count(*) FROM alerts a WHERE a.night_id = r.night_id) AS alerts,
       d.action AS decision, d.corrected_severity
FROM results r
JOIN raw_nights n ON n.night_id = r.night_id
JOIN patients p ON p.patient_id = n.patient_id
LEFT JOIN LATERAL (SELECT action, corrected_severity FROM decisions
                   WHERE result_id = r.result_id ORDER BY created_at DESC LIMIT 1) d ON true
ORDER BY p.patient_id, r.created_at DESC
"""

RESULT_SQL = """
SELECT r.result_id, r.night_id, n.patient_id, r.ahi, r.severity, r.event_count, r.model, r.model_version,
       r.carbon_mode, r.region, r.gco2, r.llm_summary, r.llm_gco2, r.deadline_met, r.created_at
FROM results r JOIN raw_nights n ON n.night_id = r.night_id
WHERE r.result_id = %s
"""
SPO2_SQL = "SELECT spo2 FROM raw_nights WHERE night_id = %s"
ALERTS_SQL = "SELECT minute, spo2_min FROM alerts WHERE night_id = %s ORDER BY minute"
TREND_SQL = """
SELECT r.night_id, r.ahi, r.created_at
FROM results r JOIN raw_nights n ON n.night_id = r.night_id
WHERE n.patient_id = %s ORDER BY r.created_at
"""
INSERT_SQL = ("INSERT INTO decisions (result_id, doctor, action, corrected_severity, comment) "
              "VALUES (%(result_id)s, %(doctor)s, %(action)s, %(corrected_severity)s, %(comment)s) "
              "RETURNING decision_id")


class Database:
    """Reads every table it needs, writes only decisions (DB user doctor_dashboard, ADR 0007)."""

    def __init__(self, url=DATABASE_URL):
        import psycopg
        from psycopg.rows import dict_row
        self.conn = psycopg.connect(url, autocommit=True, row_factory=dict_row)

    def rows(self, sql, *args):
        return self.conn.execute(sql, args).fetchall()

    def patients(self):
        return sort_patients(self.rows(LIST_SQL))

    def report(self, result_id):
        result = self.rows(RESULT_SQL, result_id)[0]
        spo2 = self.rows(SPO2_SQL, result["night_id"])
        return {"result": result,
                "spo2": spo2_per_minute(spo2[0]["spo2"] if spo2 else []),
                "alerts": self.rows(ALERTS_SQL, result["night_id"]),
                "trend": self.rows(TREND_SQL, result["patient_id"])}

    def save(self, row):
        return self.conn.execute(INSERT_SQL, row).fetchone()["decision_id"]


def main():
    import pandas as pd
    import streamlit as st

    st.set_page_config(page_title="Sleep apnea screening", layout="wide")
    st.title("Sleep apnea screening – results for the doctor")

    @st.cache_resource
    def database():
        return Database()

    db = database()

    # ---- 1. patient list (UC4 steps 1-5)
    patients = db.patients()
    if not patients:
        st.info("No results yet. The nights are analysed by 08:00.")
        return
    table = pd.DataFrame([{"patient": r["label"], "night": r["night_id"], "AHI": r["ahi"],
                           "severity": r["final_severity"], "alerts": r["alerts"],
                           "to review": "yes" if r["to_review"] else "", "model": r["model"]}
                          for r in patients])
    st.subheader("Patients, most severe first")
    st.dataframe(table, hide_index=True, width="stretch")

    # ---- 2. report of one night (UC4 steps 6-14)
    choice = st.selectbox("Open the report of", patients,
                          format_func=lambda r: f"{r['label']} – night {r['night_id']} – {r['final_severity']}")
    rep = db.report(choice["result_id"])
    res = rep["result"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("AHI (events / hour)", f"{res['ahi']:.1f}")
    c2.metric("Severity", choice["final_severity"])
    c3.metric("Model", f"{res['model']} {res['model_version'] or ''}")
    c4.metric("CO₂ of the analysis", f"{(res['gco2'] or 0) + (res['llm_gco2'] or 0):.3f} g")
    st.write(res["llm_summary"] or "_No summary (the LLM did not answer)._")

    st.subheader("SpO₂ per minute (lowest value), alert minutes in red")
    chart = pd.DataFrame({"SpO₂ %": rep["spo2"]})
    chart["alert"] = None
    for a in rep["alerts"]:
        if a["minute"] < len(chart):
            chart.loc[a["minute"], "alert"] = a["spo2_min"]
    st.line_chart(chart, color=["#1f77b4", "#d62728"])

    if len(rep["trend"]) > 1:
        st.subheader("AHI of the patient's nights")
        st.line_chart(pd.DataFrame(rep["trend"]).set_index("created_at")["ahi"])

    # ---- 3. decision (UC4 steps 15-21)
    st.subheader("Decision")
    with st.form("decision"):
        doctor = st.text_input("Doctor", DOCTOR)
        action = st.radio("The result is", ["approve", "correct"], horizontal=True,
                          format_func=lambda a: "right (approve)" if a == "approve" else "wrong (correct)")
        new = st.selectbox("Corrected severity (only for a correction)", SEVERITIES,
                           index=max(severity_rank(res["severity"]), 0))
        comment = st.text_input("Comment (optional)")
        if st.form_submit_button("Save"):
            try:
                row = decision_row(res["result_id"], doctor, action,
                                   new if action == "correct" else None, comment)
                decision_id = db.save(row)
                st.success(f"Saved as decision {decision_id}. The patient list shows it after a refresh.")
            except ValueError as e:
                st.error(str(e))


if __name__ == "__main__":
    main()
