# ADR 0010: How we measure CO₂

- **Status:** Accepted
- **Date:** 28.11.2026
- **Use cases:** UC2, UC5, UC6, UC7

## Context
"Measured footprint" is one of our non-functional requirements and 10 % of the grade. We need a number in
gCO₂ for three very different steps: training a model (seconds to minutes, once per version), analysing
one night (a few milliseconds of CPU per minute) and the LLM summary (a few seconds in another process,
Ollama). The carbon intensity of the regions AT / NO / PL is simulated by the carbon-scheduler.

## Options
1. **CodeCarbon everywhere:** one tool, real measurement of CPU / RAM power. But CodeCarbon reads the power
   every few seconds: a night-minute takes milliseconds, so it measures nothing, and it cannot see the
   Ollama process. It also needs its own carbon data, not our simulated intensity.
2. **Only an estimate everywhere** (CPU time × power × intensity): simple and the same everywhere, but
   training is long enough to be measured, and an estimate is weaker for the grade.
3. **Each step with the method that fits it:** CodeCarbon for training, the estimate for the detector
   and the LLM, always with the intensity of the region where the step ran.

## Decision
We use option 3.

| Step | Method | Stored in |
|---|---|---|
| Training (model-trainer) | CodeCarbon `OfflineEmissionsTracker` around the training, country of the region (AT → AUT, NO → NOR, PL → POL) | `model_versions.kwh`, `.gco2` |
| One night (apnea-detector) | CPU seconds of the analysis (`thread_time`) × `CPU_WATTS` (15 W) / 3.6e6 × intensity of the newest `carbon-signal` | `results.kwh`, `.gco2`, `detector_gco2_total` |
| LLM summary (ahi-triage) | Ollama run time × `LLM_WATTS` (30 W) × intensity of the night | `results.llm_gco2`, `triage_llm_gco2_total` |
| Model comparison | the same estimate as the detector, for each model on the same night (`scripts/compare_models.py`) | doc/co2-tradeoffs.md, Grafana "System health" |

Only the energy **inside our containers** is counted (no network, no storage, no embodied CO₂ of the hardware).

## Consequences
- Every number has the same unit (gCO₂) and uses the same intensity as the decision that caused it, so
  "wait for NO" or "use the fast rule" shows up directly in the numbers.
- The night and LLM numbers are estimates: `CPU_WATTS` and `LLM_WATTS` are assumptions (laptop CPU,
  small GPU-less model). We compare orders of size, not decimals (doc/co2-tradeoffs.md, section 4).
- CPU time differs between machines (laptop, kind, GitHub runner), so the comparison script is run again
  on the demo machine.
- The intensity is simulated (ADR 0004). With a real source (e.g. Electricity Maps) only the
  carbon-scheduler would change.
