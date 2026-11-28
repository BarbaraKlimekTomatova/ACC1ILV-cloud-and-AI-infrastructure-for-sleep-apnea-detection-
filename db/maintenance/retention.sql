-- Data retention in PostgreSQL (doc/data-privacy.md). Owner: Aliénor.
-- NOT in db/init/: run it as the admin user (postgres), e.g. once a night:
--   psql -U postgres -d sleep_apnea -v signal_days=90 -f db/maintenance/retention.sql
--   kubectl exec -i postgres-0 -- psql -U postgres -d sleep_apnea -f - < db/maintenance/retention.sql
-- No service user may delete or change these rows (ADR 0007), so this is the only place where it happens.
--
-- 1. Raw signals (the biggest and most personal data: the whole night, second by second) are
--    emptied after :signal_days days (default 90) when the result of the night is reviewed by a doctor.
--    The row of the night stays (results, alerts and decisions point to it), only the 4 arrays are emptied.
-- 2. Results, alerts, decisions and the patient card are the medical record of the screening and stay
--    (the doctor's documentation duty), they are never deleted by this script.
-- 3. carbon_decisions (no health data) older than 1 year are deleted.

\if :{?signal_days}
\else
  \set signal_days 90
\endif

BEGIN;

UPDATE raw_nights n
SET spo2 = '[]', flow = '[]', thorax = '[]', abdomen = '[]'
WHERE n.recorded_at < now() - make_interval(days => :signal_days)
  AND jsonb_array_length(n.spo2) > 0
  AND EXISTS (SELECT 1 FROM results r JOIN decisions d ON d.result_id = r.result_id
              WHERE r.night_id = n.night_id);

DELETE FROM carbon_decisions WHERE at < now() - interval '1 year';

COMMIT;

SELECT count(*) FILTER (WHERE jsonb_array_length(spo2) = 0) AS nights_without_signals,
       count(*)                                          AS nights
FROM raw_nights;
