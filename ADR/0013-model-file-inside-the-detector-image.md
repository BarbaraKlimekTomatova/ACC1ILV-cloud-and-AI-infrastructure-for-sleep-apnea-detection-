# ADR 0013: Model file inside the detector image

- **Status:** Accepted
- **Date:** 28.11.2026
- **Use cases:** UC2, UC7

## Context
The apnea-detector needs `model.joblib` (the accurate model). The model-trainer makes a new version
every week (UC7), and a version may only be used if its F1 passes the gate (ADR 0005). The detector
scales to 3 pods and moves between nodes (ADR 0004), so every new pod must get the same model fast.

## Options
1. **Shared volume (PVC) with the newest model:** a new model is used without a new image, but every pod
   needs the volume (ReadWriteMany is not available on kind), and a rejected model could be read by mistake.
2. **Model registry / object store (MLflow, GCS):** the cleanest for many models, but one more service
   to run and to secure for one file of a few MB.
3. **Model file inside the image:** the image is built only after the F1 gate; image tag = code + model.

## Decision
We use option 3. `services/apnea-detector/Dockerfile` copies `models/model.joblib`. In CD (ADR 0014) the
model is trained and must pass the F1 gate before any image is built; the image gets the label
`apnea.model-version`. The fast mode needs no file (the rule `rule-v1`, services/common/fast_model.py).

## Consequences
- A pod always starts with a model that passed the gate; no rejected model can reach production.
- Rollback = deploy the previous image tag; code and model always match (same feature code, ADR 0008).
- A new model needs a new image and a rolling update (a few seconds, the nights wait in Kafka).
- The model-trainer CronJob still writes its files to the PVC `models` and the table `model_versions`
  for the record; the deployed model comes from the image.
- The image is a few MB bigger. Acceptable for one small model; with many or large models option 2 is better.
