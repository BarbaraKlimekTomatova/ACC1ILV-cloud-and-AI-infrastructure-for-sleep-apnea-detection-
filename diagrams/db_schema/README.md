# Database schema (ER diagram)

Logical view of the 4+1 model (the data). Source (PlantUML): [AB_database-schema.puml](AB_database-schema.puml) · Image: [AB_database-schema.png](AB_database-schema.png). Owners: Aliénor, Barbara.

Entity-relationship notation (crow's foot): every box is one table of the database `sleep_apnea`, `«PK»` = primary key,
`«FK»` = foreign key, `«UK»` = unique, `*` = required (NOT NULL). `||--o{` = one to zero or many.
The colour shows the owner of the table; only the owner's service writes it ([ADR 0007](../../ADR/0007-one-postgresql-database-with-table-ownership.md)).

![Database schema](AB_database-schema.png)

| Table | Written by | Owner | Relations | SQL |
| --- | --- | --- | --- | --- |
| `patients` | seed script | Aliénor | 1 – 0..* `raw_nights` | `db/init/01_patients.sql` |
| `raw_nights` | apnea-detector | Barbara | 1 – 0..* `results`, 1 – 0..* `alerts` | `db/init/02_raw_nights.sql` |
| `results` | ahi-triage | Barbara | 1 – 0..* `decisions`; FK `model_version` → `model_versions` | `db/init/03_results.sql` |
| `model_versions` | model-trainer | Barbara | 1 – 0..* `results`; the model file is in `artifact` (BYTEA, ADR 0013) | `db/init/04_model_versions.sql` |
| `alerts` | alert-service | Aliénor | FK `night_id` → `raw_nights` | `db/init/05_alerts.sql` |
| `decisions` | doctor-dashboard | Aliénor | FK `result_id` → `results` (audit log, INSERT only) | `db/init/06_decisions.sql` |
| `carbon_decisions` | carbon-scheduler | Aliénor | none on purpose: a decision log that only people and Grafana read | `db/init/07_carbon_decisions.sql` |

All columns, types and database users are described in [doc/database-tables.md](../../doc/database-tables.md).
