# ADR 0013: Start model in the detector image, new models through model_versions

## Status

Accepted

## Context
The apnea-detector needs `model.joblib` (the accurate model). The model-trainer makes a new version
every week in a low-carbon window (UC7, ADR 0005), and a version may only be used if its F1 passes the gate.
The detector scales to 3 pods and moves between nodes (ADR 0004), so every pod must get the same model fast.
The training runs as a Job inside the cluster, so the new model has to get from that Job to the detector.

## Options
1. **Shared volume (PVC) with the newest model:** a new model is used without a new image, but every pod
   needs the volume (ReadWriteMany is not available on kind, the detector moves between nodes), and a
   rejected model could be read by mistake.
2. **Model registry / object store (MLflow, GCS):** the cleanest for many models, but one more service
   to run and to secure for one file of a few MB.
3. **Model file only inside the image:** every new model needs a new image from CD. The training would
   then run in GitHub Actions, not in the cluster and not in a low-carbon window (against ADR 0005).
4. **Start model in the image, new models in the table `model_versions`:** the training Job stores the
   model file in `model_versions.artifact` and runs the F1 gate; the detector loads the newest approved one.

## Decision
We use option 4. `services/apnea-detector/Dockerfile` copies `models/model.joblib` as the **start model**
(built in CD after the F1 gate, ADR 0014), so a new pod can work at once. The start model is the version
`accurate-v0`, a fixed row in `model_versions` (`results.model_version` is a foreign key). The training Job (started by the
carbon-scheduler in a low-carbon window) inserts the new version with the model file in
`model_versions.artifact`; `gate.py` in the same Job sets `approved` or `rejected`. Every `MODEL_CHECK_S`
(300 s) the detector reads the newest **approved** accurate model, checks that it was trained on the same
features (ADR 0008) and uses it for the next minutes, without a new image or a restart.
The fast mode needs no file (the rule `rule-v1`, services/common/fast_model.py).

## Consequences
- Only a model that passed the F1 gate is ever used: a `pending` or `rejected` row is never loaded.
- Training, gate and handoff run inside the cluster and in a low-carbon window (ADR 0005); no CD run is needed for a new model.
- Works on kind and GKE and when the detector moves between nodes: no shared volume.
- The model file (about 3 MB) is stored in PostgreSQL; the detector has one more small loop (`detector_model_swaps_total` in `/metrics`).
- Rollback = set the bad version to `rejected`; the detector keeps or goes back to the previous approved version at its next start (the image still has the start model).
