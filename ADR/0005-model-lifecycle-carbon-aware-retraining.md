# ADR 0005: Model lifecycle – carbon-aware retraining

## Status

Accepted

## Context
The apnea-detector uses an AI model. Training uses much more energy than one analysis, and a bad new model could harm patients. We need a repeatable way to train, check and deploy new model versions.

## Options
1. **Train inside the running detector:** no extra parts, but it uses energy all the time and the model can change without any check.
2. **Train by hand on a laptop and copy the file:** cheap, but not repeatable and not measured.
3. **Training as a Kubernetes Job in the CI/CD pipeline, started only in a low-carbon window:** the new model is tested and versioned before use.

## Decision
We use option 3. The carbon-scheduler starts the training Job when the carbon mode is `low_carbon` and the newest model is older than 7 days (UC5); the team can also start it by hand or after a drift warning (UC6). Nobody waits for a window: the CronJob `model-trainer` is only the suspended template of the Job. Before training, the Job checks that the newest carbon mode is `low_carbon`; it trains the model, measures F1 and CO₂ (CodeCarbon) and saves a new model version (with the model file) in `model_versions`. The F1 gate runs in the same Job: the version is `approved` only if its F1 score is above our threshold and not worse than the current model. The apnea-detector then loads the newest approved version by itself, without a new image (ADR 0013). The same F1 gate also runs in GitHub Actions on every change of the trainer code.

## Consequences
- Training runs at the cleanest time and its CO₂ is measured.
- A worse model never reaches the patients (F1 gate).
- Every result in the database stores the model version, so we know which model analysed which night.
- The pipeline is more complex than copying a file.
