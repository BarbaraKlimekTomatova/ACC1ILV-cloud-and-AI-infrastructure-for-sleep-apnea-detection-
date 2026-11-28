# doctor-dashboard

UC4 ([Review and approve a result](../../diagrams/sequences/A_UC4-review-a-result.md)), UC3 (alerts on the report).
Owner: Barbara. Everything is in `dashboard.py`, start with
`streamlit run services/doctor-dashboard/dashboard.py` (http://localhost:8501).

```
results, raw_nights, alerts, patients (PostgreSQL) ──► doctor-dashboard ──► decisions (audit log)
```

It reads everything from PostgreSQL; there is no Kafka topic for the results.
DB user `doctor_dashboard`: reads all tables, writes **only** `decisions`, INSERT only (ADR 0007).

1. **Patient list:** the newest result of every patient, most severe first (the doctor's corrected
   severity wins), then the highest AHI. Nights without a decision ("to review") and with alerts are marked.
2. **Report of one night:** AHI, severity, model and model version, CO₂ of the analysis + LLM summary,
   the LLM summary itself, SpO₂ per minute (lowest valid value, < 50 % = artefact) with the alert minutes,
   and the AHI of the patient's earlier nights.
3. **Decision:** approve, or correct the severity (+ comment). One new row in `decisions`; old rows are
   never changed. `correct` needs the new severity, `approve` has none (the same rule as `06_decisions.sql`).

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
