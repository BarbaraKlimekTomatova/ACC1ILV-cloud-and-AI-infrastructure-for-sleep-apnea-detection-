-- model_versions: one row per model version, written by model-trainer (Barbara)
-- results.model_version is a foreign key to model_versions.version (added at the end of this file,
-- because results is created before this table in 03_results.sql)

CREATE TABLE IF NOT EXISTS model_versions (
    version         TEXT PRIMARY KEY,                               -- e.g. accurate-v3
    model           TEXT NOT NULL CHECK (model IN ('fast', 'accurate')),
    trained_at      TIMESTAMPTZ DEFAULT now(),                      -- when the training finished
    train_nights    INT  CHECK (train_nights >= 0),                 -- how many nights were used
    doctor_corrections_used INT  CHECK (doctor_corrections_used >= 0),  -- how many doctor corrections (decisions.action = correct) were used
    triggered_by    TEXT CHECK (triggered_by IN ('schedule', 'manual', 'drift')),  -- carbon-scheduler (weekly, low carbon), team, or monitoring

    -- quality on the held-out Apnea-ECG nights
    f1              REAL CHECK (f1 BETWEEN 0 AND 1),
    precision_score REAL CHECK (precision_score BETWEEN 0 AND 1),
    recall_score    REAL CHECK (recall_score BETWEEN 0 AND 1),

    -- CO2 of the training (CodeCarbon)
    kwh             REAL CHECK (kwh >= 0),
    gco2            REAL CHECK (gco2 >= 0),
    region          TEXT CHECK (region IN ('AT', 'NO', 'PL')),

    -- F1 gate in CI/CD
    status          TEXT DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
    artifact_path   TEXT,                                           -- where the model file was saved by the trainer
    artifact        BYTEA                                           -- the .joblib file; apnea-detector loads the newest approved one
);

-- databases created before this column existed
ALTER TABLE model_versions ADD COLUMN IF NOT EXISTS artifact BYTEA;

-- the two versions that are not trained by the training Job:
--   accurate-v0  the start model built into the apnea-detector image (train.py --no-db), F1 0.906
--   rule-v1      the fast model, a rule in services/common/fast_model.py, F1 0.832
-- The Job's versions start at accurate-v1. artifact is empty: these models are not loaded from here.
INSERT INTO model_versions (version, model, train_nights, triggered_by, f1, status, artifact_path)
VALUES ('accurate-v0', 'accurate', 20, 'manual', 0.906, 'approved', 'models/model.joblib (in the apnea-detector image)'),
       ('rule-v1',     'fast',     0,  'manual', 0.832, 'approved', 'services/common/fast_model.py')
ON CONFLICT (version) DO NOTHING;

-- every result points to the model version that analysed the night
ALTER TABLE results DROP CONSTRAINT IF EXISTS results_model_version_fkey;
ALTER TABLE results ADD CONSTRAINT results_model_version_fkey
    FOREIGN KEY (model_version) REFERENCES model_versions(version);