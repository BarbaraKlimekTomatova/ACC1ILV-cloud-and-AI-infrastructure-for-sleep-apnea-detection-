"""doctor-dashboard (UC4, UC3). Owner: Barbara.

    streamlit run services/doctor-dashboard/dashboard.py

The doctor's view, as in the UC4 sequence diagram (diagrams/sequences/A_UC4-review-a-result.md),
written for people: plain words first, technical details folded away.
Everything comes from PostgreSQL, there is no Kafka here:
  1. greeting and worklist (sidebar): "please look today" (to review and severe or with alerts),
     "waiting for you" (to review), "already reviewed"
  2. the patient as a person (age, sex, BMI, why the test was ordered, medication, recording),
     the night as a short story (LLM summary, or a sentence made from the numbers), the SpO2 chart
     with the alert minutes, "at a glance" numbers, AHI trend, technical details (model, F1,
     carbon mode, region, CO2, deadline, PhysioNet record), the length of the recording and the share
     of missing signal, the breathing (flow, thorax, abdomen) per minute and a closer look at one minute
  3. "Do you agree?" -> approve or correct the severity -> one new row in decisions (audit log,
     INSERT only as DB user doctor_dashboard, ADR 0007); old rows are never changed
  4. folded away at the bottom, for IT support (not the doctor): "Model & carbon", read only:
     model versions (F1, precision, recall, CO2 of training, status), which model analysed the
     nights, the newest carbon decisions (mode, region). Switching day / night: scripts/demo.sh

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


SEX = {"F": "female", "M": "male"}


def patient_card(row):
    """patients row -> (label, text) pairs for the patient card; missing values are shown as "–"."""
    row = row or {}
    def text(v):
        return "–" if v is None or (isinstance(v, str) and not v.strip()) else str(v)
    bmi = row.get("bmi")
    source = row.get("source_record")
    return [("Patient", text(row.get("label"))),
            ("Age", text(row.get("age"))),
            ("Sex", SEX.get(row.get("sex"), text(row.get("sex")))),
            ("BMI", "–" if bmi is None else f"{bmi:.1f}"),
            ("Diagnosis", text(row.get("diagnosis"))),
            ("Comorbidities", text(row.get("comorbidities"))),
            ("Medications", text(row.get("medications"))),
            ("Notes", text(row.get("notes"))),
            ("Recording", f"PhysioNet UCDDB, record {source}" if source else "–")]


def greeting(hour):
    """Greeting for the hour of the day."""
    return "Good morning" if 5 <= hour < 12 else "Good afternoon" if hour < 18 else "Good evening"


def needs_attention(row):
    """Not reviewed yet and severe or with alerts: the doctor should look today."""
    return row.get("to_review") and (row.get("final_severity") == "severe" or row.get("has_alerts"))


def worklist_groups(rows):
    """Sorted patient rows -> the three groups of the sidebar, in this order."""
    groups = {"Please look today": [], "Waiting for you": [], "Already reviewed": []}
    for r in rows:
        key = ("Please look today" if needs_attention(r)
               else "Waiting for you" if r.get("to_review") else "Already reviewed")
        groups[key].append(r)
    return groups


def patient_story(patient):
    """patients row -> one sentence about the person, e.g. '52-year-old man · BMI 28.9 · ...'."""
    patient = patient or {}
    who = {"F": "woman", "M": "man"}.get(patient.get("sex"), "patient")
    parts = [f"{patient['age']}-year-old {who}" if patient.get("age") is not None else who.capitalize()]
    if patient.get("bmi") is not None:
        parts.append(f"BMI {patient['bmi']:.0f}")
    if patient.get("diagnosis"):
        parts.append(f"referred for: {patient['diagnosis']}")
    return " · ".join(parts)


def spo2_stats(spo2, low_limit=50):
    """raw_nights.spo2 (1 value per second) -> lowest, mean and share of time below 90 % (T90)."""
    ok = [v for v in (spo2 or []) if v is not None
          and not (isinstance(v, float) and math.isnan(v)) and low_limit <= v <= 100]
    if not ok:
        return {"lowest": None, "mean": None, "below_90": None}
    return {"lowest": min(ok), "mean": sum(ok) / len(ok), "below_90": sum(v < 90 for v in ok) / len(ok)}


def night_story(result, stats, alerts):
    """A plain sentence about the night when there is no LLM summary."""
    text = f"Breathing paused or became shallow about {result['ahi']:.0f} times every hour of the recording."
    if stats.get("lowest") is not None:
        text += f" The lowest oxygen value was {stats['lowest']:.0f} %"
        text += (f", and it fell below 80 % in {len(alerts)} alert minutes." if alerts else ".")
    return text


def trend_text(trend):
    """AHI of the patient's nights (oldest first) -> 'first test', 'better', 'worse' or 'stable'."""
    ahis = [t["ahi"] for t in trend or [] if t.get("ahi") is not None]
    if len(ahis) < 2:
        return "first test"
    diff = ahis[-1] - ahis[-2]
    return "worse" if diff > 2 else "better" if diff < -2 else "stable"


def carbon_now(decisions):
    """carbon_decisions rows (newest first) -> current mode, region and intensity as far as the log knows.
    pause = high carbon, resume = low carbon, move = the detector's region."""
    now = {"mode": None, "region": None, "intensity": None, "at": None}
    for d in decisions or []:
        if now["mode"] is None and d.get("action") in ("pause", "resume"):
            now["mode"] = "high carbon" if d["action"] == "pause" else "low carbon"
        if now["region"] is None and d.get("action") == "move":
            now["region"] = d.get("region")
        if now["intensity"] is None and d.get("carbon_intensity") is not None:
            now["intensity"] = d["carbon_intensity"]
        if now["at"] is None:
            now["at"] = d.get("at")
    return now


BREATH_HZ = 4                                           # flow, thorax, abdomen: 4 values per second
SIGNALS = ("flow", "thorax", "abdomen")


def _valid(v):
    return v is not None and not (isinstance(v, float) and math.isnan(v))


def recording_info(spo2, received=None):
    """raw_nights.spo2 (1 value per second) -> hours recorded and the share of seconds without a value.
    The night's start time is not stored; `received` (raw_nights.recorded_at) is when it reached us."""
    spo2 = spo2 or []
    missing = sum(not _valid(v) for v in spo2) / len(spo2) if spo2 else None
    return {"hours": len(spo2) / 3600, "missing": missing, "received": received}


def breathing_per_minute(values, hz=BREATH_HZ):
    """One breathing signal (4 values per second) -> its swing (max - min) per minute, None if no value.
    A small swing = little breathing movement (apnea or hypopnea)."""
    out, per_minute = [], 60 * hz
    for m in range(0, len(values or []), per_minute):
        ok = [v for v in values[m:m + per_minute] if _valid(v)]
        out.append(max(ok) - min(ok) if ok else None)
    return out


def minute_slice(signals, minute, hz=BREATH_HZ):
    """The raw values of one minute: 60 SpO2 values and 240 values of every breathing signal."""
    out = {"spo2": (signals.get("spo2") or [])[minute * 60:(minute + 1) * 60]}
    for name in SIGNALS:
        out[name] = (signals.get(name) or [])[minute * 60 * hz:(minute + 1) * 60 * hz]
    return out


def default_minute(alerts, spo2_minutes):
    """Which minute to look at first: the first alert, else the minute with the lowest SpO2, else 0."""
    if alerts:
        return int(alerts[0]["minute"])
    valid = [(v, i) for i, v in enumerate(spo2_minutes or []) if v is not None]
    return min(valid)[1] if valid else 0


def alert_rows(alerts, limit_s=5.0):
    """alerts rows -> table for the doctor: when in the night, lowest SpO2, how fast it reached them."""
    out = []
    for a in alerts or []:
        m = int(a["minute"])
        lat = a.get("latency_s")
        out.append({"time in the night": f"{m // 60}:{m % 60:02d} h",
                    "lowest SpO₂": f"{a['spo2_min']:.0f} %",
                    "reached you after": "–" if lat is None else f"{float(lat):.1f} s",
                    "within 5 s": "–" if lat is None else ("✓" if float(lat) < limit_s else "✗ late")})
    return out


def model_text(result, model):
    """'accurate accurate-v1 (F1 0.91, trained 29 Nov 2026)'; the parts that are missing are left out."""
    extra = []
    if (model or {}).get("f1") is not None:
        extra.append(f"F1 {model['f1']:.2f}")
    if (model or {}).get("trained_at") is not None:
        extra.append(f"trained {model['trained_at']:%d %b %Y}")
    text = f"{result.get('model') or '–'} {result.get('model_version') or ''}".strip()
    return text + (f" ({', '.join(extra)})" if extra else "")


def energy_text(kwh):
    """kWh -> short text; one night needs a few milliwatt hours."""
    if kwh is None:
        return "–"
    return f"{kwh * 1e6:.1f} mWh" if kwh < 1e-3 else f"{kwh * 1000:.2f} Wh"


def co2_text(gco2):
    """gCO2 -> short text; one night is a few milligrams, so small values are shown in mg."""
    gco2 = gco2 or 0
    return f"{gco2 * 1000:.1f} mg" if gco2 < 1 else f"{gco2:.2f} g"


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
       r.carbon_mode, r.region, r.kwh, r.gco2, r.llm_summary, r.llm_gco2, r.deadline_met, r.created_at
FROM results r JOIN raw_nights n ON n.night_id = r.night_id
WHERE r.result_id = %s
"""
PATIENT_SQL = """
SELECT label, source_record, age, sex, bmi, diagnosis, comorbidities, medications, notes
FROM patients WHERE patient_id = %s
"""
SIGNALS_SQL = "SELECT spo2, flow, thorax, abdomen, recorded_at FROM raw_nights WHERE night_id = %s"
MODEL_SQL = "SELECT f1, trained_at FROM model_versions WHERE version = %s"
ALERTS_SQL = ("SELECT minute, spo2_min, extract(epoch FROM stored_at - detected_at) AS latency_s "
              "FROM alerts WHERE night_id = %s ORDER BY minute")
TREND_SQL = """
SELECT r.night_id, r.ahi, r.created_at
FROM results r JOIN raw_nights n ON n.night_id = r.night_id
WHERE n.patient_id = %s ORDER BY r.created_at
"""
MODELS_SQL = """
SELECT version, model, trained_at, triggered_by, f1, precision_score, recall_score, gco2, status
FROM model_versions ORDER BY trained_at DESC NULLS LAST, version DESC
"""
NIGHTS_BY_MODEL_SQL = """
SELECT model, model_version, count(*) AS nights, sum(gco2) AS gco2, sum(llm_gco2) AS llm_gco2,
       count(*) FILTER (WHERE deadline_met) AS on_time
FROM results GROUP BY model, model_version ORDER BY nights DESC
"""
CARBON_SQL = "SELECT at, action, region, carbon_intensity, reason FROM carbon_decisions ORDER BY at DESC LIMIT 15"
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
        signals = self.rows(SIGNALS_SQL, result["night_id"])
        signals = signals[0] if signals else {}
        patient = self.rows(PATIENT_SQL, result["patient_id"])
        raw = signals.get("spo2") or []
        model = self.rows(MODEL_SQL, result["model_version"]) if result["model_version"] else []
        return {"result": result,
                "patient": patient[0] if patient else {},
                "model": model[0] if model else {},
                "stats": spo2_stats(raw),
                "spo2": spo2_per_minute(raw),
                "recording": recording_info(raw, signals.get("recorded_at")),
                "breathing": {n: breathing_per_minute(signals.get(n) or []) for n in SIGNALS},
                "signals": {n: signals.get(n) or [] for n in ("spo2",) + SIGNALS},
                "alerts": self.rows(ALERTS_SQL, result["night_id"]),
                "trend": self.rows(TREND_SQL, result["patient_id"])}

    def team_view(self):
        """For IT support: model versions, nights per model, newest carbon decisions (read only)."""
        return {"models": self.rows(MODELS_SQL),
                "nights": self.rows(NIGHTS_BY_MODEL_SQL),
                "carbon": self.rows(CARBON_SQL)}

    def save(self, row):
        return self.conn.execute(INSERT_SQL, row).fetchone()["decision_id"]


def main():
    from datetime import datetime

    import altair as alt
    import pandas as pd
    import streamlit as st

    st.set_page_config(page_title="Doctor's dashboard – sleep apnea screening", page_icon="🩺", layout="wide")

    @st.cache_resource
    def database():
        return Database()

    db = database()

    @st.cache_data(ttl=60, show_spinner="Loading the night …")
    def report(result_id):
        return db.report(result_id)

    patients = db.patients()
    now = datetime.now()
    waiting = sum(1 for r in patients if r["to_review"])
    urgent = sum(1 for r in patients if needs_attention(r))

    # ---- greeting (UC4 steps 1-5)
    st.title("🩺 Doctor's dashboard")
    st.subheader(f"{greeting(now.hour)}, {DOCTOR} 👋")
    st.caption(f"{now:%A, %d %B · %H:%M} · {waiting} sleep tests are waiting for you"
               + (f" · {urgent} need attention today" if urgent else ""))
    if not patients:
        st.info("No sleep tests yet. The nights are analysed by 08:00.")
        return

    # ---- worklist in the sidebar
    dots = {"severe": "🔴", "moderate": "🟠", "mild": "🟡", "normal": "🟢"}
    st.session_state.setdefault("result_id", patients[0]["result_id"])
    st.sidebar.header("Your patients")
    for group, rows in worklist_groups(patients).items():
        if not rows:
            continue
        st.sidebar.caption(group)
        for r in rows:
            alerts = (f" · {r['alerts']} oxygen drop" + ("s" if r["alerts"] > 1 else "")) if r["has_alerts"] else ""
            label = f"{dots.get(r['final_severity'], '⚪')} {r['label']} — {r['final_severity']}{alerts}"
            if st.sidebar.button(label, key=f"p{r['result_id']}", width="stretch",
                                 type="primary" if r["result_id"] == st.session_state.result_id else "secondary"):
                st.session_state.result_id = r["result_id"]
                st.rerun()

    choice = next(r for r in patients if r["result_id"] == st.session_state.result_id)
    rep = report(choice["result_id"])
    res, pat, stats = rep["result"], rep["patient"], rep["stats"]

    # ---- the patient as a person and the night (UC4 steps 6-16)
    st.header(pat.get("label") or choice["label"])
    st.markdown(patient_story(pat))
    extra = [f"Takes {pat['medications']}" if pat.get("medications") not in (None, "", "None") else "No regular medication",
             f"Other conditions: {pat['comorbidities']}" if pat.get("comorbidities") not in (None, "", "None") else None,
             pat.get("notes") or None]
    st.caption(" · ".join(x for x in extra if x))

    # ---- the night as a short story
    with st.container(border=True):
        sev = choice["final_severity"]
        st.markdown(f"**{dots.get(sev, '⚪')} {sev.capitalize()} sleep apnea**" if sev != "normal"
                    else "**🟢 No sleep apnea**")
        if res["llm_summary"]:
            st.markdown(f"#### {res['llm_summary']}")
            st.caption("✍️ Written by the assistant (a small local language model) from the numbers of the night. "
                       "It helps you read the night; the decision is yours.")
        else:
            st.markdown(f"#### {night_story(res, stats, rep['alerts'])}")
            st.caption("Made from the numbers of the night (the language model was off).")
        info = rep["recording"]
        if info["hours"]:
            st.caption(("Received " + f"{info['received']:%d %b %Y} · " if info["received"] else "")
                       + f"{info['hours']:.1f} h recorded · signal missing {info['missing']:.1%}")
        else:
            st.caption("The signals of this night were deleted after 90 days (data privacy); "
                       "the result and the alerts stay in the record.")

    left, right = st.columns([1.5, 1])
    with left, st.container(border=True):
        st.markdown("**How the oxygen looked during the night**")
        chart = pd.DataFrame({"hour": [m / 60 for m in range(len(rep["spo2"]))], "SpO₂ %": rep["spo2"]})
        alerts = pd.DataFrame([{"hour": a["minute"] / 60, "SpO₂ %": a["spo2_min"]} for a in rep["alerts"]],
                              columns=["hour", "SpO₂ %"])
        line = alt.Chart(chart).mark_line().encode(
            x=alt.X("hour:Q", title="hours since the start of the recording"),
            y=alt.Y("SpO₂ %:Q", scale=alt.Scale(domain=[50, 100])))
        rule = alt.Chart(pd.DataFrame({"y": [80]})).mark_rule(strokeDash=[4, 4], color="gray").encode(y="y:Q")
        points = alt.Chart(alerts).mark_circle(color="#d62728", size=60).encode(x="hour:Q", y="SpO₂ %:Q")
        st.altair_chart(line + rule + points, width="stretch")
        st.caption("Red points: the moments you were alerted during the night (oxygen below 80 %).")

    with right, st.container(border=True):
        st.markdown("**At a glance**")
        a, b = st.columns(2)
        a.metric("Pauses per hour (AHI)", f"{res['ahi']:.0f}")
        b.metric("Events in the night", "–" if res["event_count"] is None else f"{res['event_count']}")
        a.metric("Lowest oxygen", "–" if stats["lowest"] is None else f"{stats['lowest']:.0f} %")
        b.metric("Mean oxygen", "–" if stats["mean"] is None else f"{stats['mean']:.0f} %")
        a.metric("Time below 90 %", "–" if stats["below_90"] is None else f"{stats['below_90']:.0%}")
        b.metric("Trend", trend_text(rep["trend"]))
        with st.expander("Technical details"):
            st.markdown(
                f"- Model: {model_text(res, rep['model'])}\n"
                f"- Carbon mode: {res['carbon_mode'] or '–'}, region {res['region'] or '–'}\n"
                f"- Energy of the analysis: {energy_text(res['kwh'])}\n"
                f"- CO₂: analysis {co2_text(res['gco2'])}, summary {co2_text(res['llm_gco2'])}\n"
                f"- Ready by 08:00: {'yes' if res['deadline_met'] else 'no' if res['deadline_met'] is False else '–'}\n"
                f"- Recording: PhysioNet UCDDB, record {pat.get('source_record') or res['night_id']}")

    if rep["recording"]["hours"]:
        with st.container(border=True):
            st.markdown("**Breathing during the night**")
            st.caption("How much the airflow (nose), the chest and the belly moved in every minute. "
                       "A drop means little breathing; red lines are the alert minutes.")
            names = {"flow": "Airflow", "thorax": "Chest", "abdomen": "Belly"}
            marks = pd.DataFrame({"hour": [a["minute"] / 60 for a in rep["alerts"]]}, columns=["hour"])
            for name in SIGNALS:
                values = rep["breathing"][name]
                df = pd.DataFrame({"hour": [m / 60 for m in range(len(values))], "movement": values})
                line = alt.Chart(df).mark_line().encode(
                    x=alt.X("hour:Q", title=None), y=alt.Y("movement:Q", title=names[name]))
                red = alt.Chart(marks).mark_rule(color="#d62728", opacity=0.4).encode(x="hour:Q")
                st.altair_chart(line + red, width="stretch", height=110)

        with st.container(border=True):
            st.markdown("**Look closer at one minute**")
            st.caption("The raw signals of one minute: oxygen once per second, breathing four times per second. "
                       "In an obstructive apnea the airflow almost stops while the chest and the belly still move.")
            last = max(len(rep["spo2"]) - 1, 0)
            minute = st.slider("Minute of the night", 0, last,
                               min(default_minute(rep["alerts"], rep["spo2"]), last),
                               format="%d min", key=f"minute{choice['result_id']}")
            one = minute_slice(rep["signals"], minute)
            cols = st.columns(4)
            for col, name, label, hz in zip(cols, ("spo2",) + SIGNALS,
                                            ("Oxygen (SpO₂ %)", "Airflow", "Chest", "Belly"), (1, 4, 4, 4)):
                df = pd.DataFrame({"second": [i / hz for i in range(len(one[name]))], "value": one[name]})
                col.altair_chart(alt.Chart(df).mark_line().encode(
                    x=alt.X("second:Q", title="second"),
                    y=alt.Y("value:Q", title=label, scale=alt.Scale(zero=False))),
                    width="stretch", height=160)

    with st.container(border=True):
        st.markdown(f"**Urgent alerts during the night** ({len(rep['alerts'])})")
        if rep["alerts"]:
            st.caption("Oxygen below 80 %: you were alerted right away, the night analysis did not wait. "
                       "An alert must reach you within 5 seconds.")
            st.dataframe(pd.DataFrame(alert_rows(rep["alerts"])), hide_index=True, width="stretch", height=210)
        else:
            st.caption("No oxygen drop below 80 % in this night.")

    if len(rep["trend"]) > 1:
        with st.container(border=True):
            st.markdown("**AHI of the earlier sleep tests**")
            st.line_chart(pd.DataFrame(rep["trend"]).set_index("created_at")["ahi"], height=180)

    # ---- decision (UC4 steps 17-23)
    with st.container(border=True):
        st.markdown("**Your decision**")
        with st.form("decision"):
            agree = st.radio(f"Do you agree with “{sev}”?", ["approve", "correct"], horizontal=True,
                             format_func=lambda a: "Yes, I agree" if a == "approve" else "No, I would say …")
            new = st.selectbox("Your severity (only if you do not agree)", SEVERITIES,
                               index=max(severity_rank(res["severity"]), 0))
            comment = st.text_input("Note for the record (optional)",
                                    placeholder="e.g. invite for a CPAP consultation")
            doctor = st.text_input("Signed by", DOCTOR)
            if st.form_submit_button("Save to the record", type="primary"):
                try:
                    decision_id = db.save(decision_row(res["result_id"], doctor, agree,
                                                       new if agree == "correct" else None, comment))
                    st.success(f"Saved (decision {decision_id}). Earlier decisions stay in the record.")
                except ValueError as e:
                    st.error(str(e))
        st.caption("Saved with your name and the time; earlier decisions are never changed (audit log).")

    # ---- IT support: model & carbon (read only, folded away)
    st.divider()
    with st.expander("🛠️ IT support: model & carbon (read only)", expanded=False):
        team = db.team_view()
        now_c = carbon_now(team["carbon"])
        st.caption("How the system behaves right now. Read only: nothing here changes the cluster. "
                   "To switch day and night for the demo: `bash scripts/demo.sh night | day | train | reset`.")
        st.markdown(
            "**Where the data comes from** (PostgreSQL database `sleep_apnea`, read as DB user `doctor_dashboard`):\n"
            "- **Carbon mode, region, intensity** and **What the carbon-scheduler decided** → table `carbon_decisions` "
            "(written by the carbon-scheduler)\n"
            "- **The AI model: versions** → table `model_versions` (written by the model-trainer and the F1 gate)\n"
            "- **Which model analysed the nights** → table `results` (written by ahi-triage)")
        a, b, c = st.columns(3)
        mode = now_c["mode"] or "–"
        a.metric("Carbon mode", ("🌙 " if mode == "high carbon" else "☀️ " if mode == "low carbon" else "") + mode)
        b.metric("Detector runs in", now_c["region"] or "–")
        c.metric("Carbon intensity", "–" if now_c["intensity"] is None else f"{now_c['intensity']:.0f} gCO₂/kWh")

        st.markdown("**What the carbon-scheduler decided** (newest first)")
        st.dataframe(pd.DataFrame(team["carbon"], columns=["at", "action", "region", "carbon_intensity", "reason"]),
                     hide_index=True, width="stretch")

        st.markdown("**The AI model: versions** — used only if F1 ≥ 0.80 and not worse than the current one (F1 gate)")
        st.dataframe(pd.DataFrame(team["models"], columns=["version", "model", "trained_at", "triggered_by", "f1",
                                                           "precision_score", "recall_score", "gco2", "status"]),
                     hide_index=True, width="stretch")

        st.markdown("**Which model analysed the nights**")
        nights = pd.DataFrame(team["nights"], columns=["model", "model_version", "nights", "gco2", "llm_gco2", "on_time"])
        if not nights.empty:
            nights["CO₂ analysis"] = nights["gco2"].map(co2_text)
            nights["CO₂ summaries"] = nights["llm_gco2"].map(co2_text)
            nights["ready by 08:00"] = nights["on_time"].astype(str) + " / " + nights["nights"].astype(str)
        st.dataframe(nights.drop(columns=["gco2", "llm_gco2", "on_time"], errors="ignore"),
                     hide_index=True, width="stretch")

if __name__ == "__main__":
    main()
