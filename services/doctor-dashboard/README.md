# doctor-dashboard

UC4 ([Review and approve a result](../../diagrams/sequences/A_UC4-review-a-result.md)), UC3 (alerts on the report).
Owner: Barbara. Everything is in `dashboard.py`, start with
`streamlit run services/doctor-dashboard/dashboard.py` (http://localhost:8501).

```
results, raw_nights, alerts, patients (PostgreSQL) ──► doctor-dashboard ──► decisions (audit log)
```

It reads everything from PostgreSQL; there is no Kafka topic for the results.
DB user `doctor_dashboard`: reads all tables, writes **only** `decisions`, INSERT only (ADR 0007).

The page is called **Doctor's dashboard** and is written for people: plain words first, technical details folded away.

1. **Greeting and worklist** (sidebar): "Good morning, Dr. …", how many tests are waiting and how many need
   attention today. Patients in three groups: *Please look today* (not reviewed, severe or with alerts),
   *Waiting for you*, *Already reviewed*; a coloured dot per severity.
2. **The patient and the night:** the patient as a person (age, sex, BMI, why the test was ordered,
   medication), the night as a short story (the LLM summary, or a sentence made from the numbers when the
   LLM is off), when the night was received, how long it was recorded and how much signal is missing, the SpO₂ chart
   over the hours of the night with the alert minutes as red points, the breathing (airflow, chest, belly) per
   minute, *Look closer at one minute* (the raw signals of one minute, 1 Hz and 4 Hz),
   *At a glance* (AHI, events, lowest and mean oxygen, time below 90 %, trend), *Urgent alerts during the night* (time,
   lowest SpO₂, how fast the alert reached the doctor, within 5 s) and *Technical details* (model, its F1 and training
   date from `model_versions`, carbon mode, region, energy in kWh, CO₂ of the analysis and of the summary, deadline 08:00, PhysioNet record), AHI of earlier tests.
3. **Your decision:** "Do you agree?" → approve, or correct the severity, + a note. One new row in
   `decisions` (audit log); old rows are never changed. `correct` needs the new severity, `approve` has
   none (the same rule as `06_decisions.sql`).
4. **IT support: model & carbon** (folded away at the bottom, read only, not for the doctor): carbon mode,
   region and intensity from the newest `carbon_decisions`, the decision log, the model versions from
   `model_versions` (F1, precision, recall, CO₂ of training, status) and which model analysed how many
   nights (CO₂, ready by 08:00). Nothing here changes the cluster; switching day and night for the demo is
   `bash scripts/demo.sh night | day | fastday | train | status | reset`.

Out of scope: login for doctors (the name is typed in the form, `DOCTOR` is the default).

**Python 3.12, 3.13 or 3.14** (Docker and CI use 3.12).

## Run

```
pip install -r services/doctor-dashboard/requirements.txt
streamlit run services/doctor-dashboard/dashboard.py
```

- docker compose: `docker compose up -d --build doctor-dashboard` → http://localhost:8501
- Kubernetes: [`k8s/doctor-dashboard.yaml`](../../k8s/doctor-dashboard.yaml) (Deployment + Service, built and loaded by `k8s/apps.sh`),
  then `kubectl port-forward service/doctor-dashboard 8501:8501`

| Variable | Default |
|---|---|
| `DATABASE_URL` | `postgresql://doctor_dashboard:dev_doctor_dashboard@localhost:5432/sleep_apnea` |
| `DOCTOR` | `Dr. Demo` (default name in the decision form) |

## Tests

```
pytest tests/doctor-dashboard
```

The logic (sorting, decision rows, SpO₂ per minute) needs no Streamlit and no database. With
`DASHBOARD_TEST_DB` (as `doctor_dashboard`) and `DASHBOARD_TEST_ADMIN_DB` (as `postgres`, for the rows of the
other services) one test also runs the queries and the decision INSERT on a real database
(CI: `.github/workflows/doctor-dashboard.yml`).
