# Architecture Decision Records

The decisions that shape our architecture. Small technology choices (kind, JSON schemas, PhysioNet data, Streamlit …) are in the main README.

| # | Decision | Use cases |
| --- | --- | --- |
| [0001](0001-kafka-as-a-buffer-for-time-shifting.md) | Kafka as a buffer for time-shifting | UC1, UC2, UC5 |
| [0002](0002-separate-alert-path-that-never-waits.md) | Separate alert path that never waits | UC3, UC5 |
| [0003](0003-carbon-aware-strategy.md) | Carbon-aware strategy | UC2, UC5 |
| [0004](0004-carbon-aware-redeployment.md) | Carbon-aware redeployment | UC5 |
| [0005](0005-model-lifecycle-carbon-aware-retraining.md) | Model lifecycle – carbon-aware retraining | UC7, UC2 |
| [0006](0006-monitoring-system-and-ai-behaviour.md) | Monitoring of system health and AI behaviour | UC6 |
| [0007](0007-one-postgresql-database-with-table-ownership.md) | One PostgreSQL database, each table owned by one service | UC1–UC4 |
| [0008](0008-one-feature-code-for-training-and-live.md) | One feature code for training and live analysis | UC2, UC7 |
| [0009](0009-llm-summary-with-a-local-model.md) | LLM summary for the doctor with a small local model | UC2, UC4 |
| [0010](0010-how-we-measure-co2.md) | How we measure CO₂ (CodeCarbon for training, CPU time × power × intensity for nights and the LLM) | UC2, UC5, UC6, UC7 |
| [0011](0011-open-physionet-data.md) | Open PhysioNet data instead of generated or real patient data | UC1, UC2, UC7 |
| [0012](0012-at-least-once-delivery-idempotent-consumers.md) | At-least-once delivery and idempotent consumers | UC1, UC2, UC3 |
| [0013](0013-model-file-inside-the-detector-image.md) | Start model in the detector image, new models through `model_versions` | UC2, UC7 |
| [0014](0014-container-registry-and-cd.md) | Container registry (ghcr.io) and continuous deployment | all, UC7 |
| [0015](0015-gcp-deployment-on-one-vm-with-kind.md) | GCP deployment on one Compute Engine VM with kind in europe-north1 (instead of GKE for the demo) | all |

Each ADR has the sections status, context, options, decision and consequences (including the sustainability trade-offs).
