# Measured CO₂ and sustainability trade-offs

For the presentation (one slide): what one part of the system costs in gCO₂ and what we gain or lose for it.
Team member 1 part (Barbara): training, one night in the detector, the LLM summary and the AHI effect.
Team member 2 part (Aliénor): the model comparison (section 5) and the effect of waiting / moving region (section 6).

## 1. gCO₂ per step

| Step | How it is measured | Value | Source |
| --- | --- | ---: | --- |
| Training the accurate model (once per new version, UC7) | CodeCarbon around the training (ADR 0010) | **≈ 0.021 g** (0.00019 kWh, 24 s, region AT, MacBook, 25 Nov) | `model_versions.gco2`, `train.py` prints `training energy: ... gCO2` |
| One night in the apnea-detector, accurate model | CPU time × CPU power × carbon intensity | **≈ 0.002–0.003 g** (kind: 0.0015–0.0022, 5 nights = 0.009 g; docker compose 25 Nov: 0.0024–0.0029, 5 nights = 0.013 g) | `detector_gco2_total`, `results.gco2`, [nfr-results.md](nfr-results.md), `scripts/compose-e2e.sh` |
| One night, fast rule (high_carbon) | same | **≈ 50× less for the classification** (below 1 ms instead of about 50 ms CPU per night); the features cost the same in both modes | [model-limits.md](model-limits.md) |
| LLM summary of one night (Ollama, llama3.2:1b) | Ollama run time × `LLM_WATTS` (30 W) × carbon intensity | 🟡 run below (formula: 3 s → 0.0075 g at 300 gCO₂/kWh) | `results.llm_gco2`, `triage_llm_gco2_total` |

Order of size: one training ≈ 10 nights of analysis, and it runs only for a new model version, not every night.
One LLM summary of a few seconds costs about as much as several nights of analysis.
So the LLM is the first thing to switch off in high carbon (`USE_LLM: "0"`), not the accurate model.

## 2. What we gain or lose

| Choice | We save | We lose |
| --- | --- | --- |
| Fast rule instead of the accurate model (high_carbon close to 08:00, ADR 0003) | CPU of the classification (about 50×) | F1 0.906 → 0.832, precision 0.850 → 0.714; no apnea / hypopnea split; AHI too high (ucddb013 moderate → severe, ucddb017 mild → moderate) |
| Wait for low carbon at night (detector pauses) | the night runs at a lower carbon intensity (at 01:00 in the simulation: PL ≈ 750, AT ≈ 380, NO ≈ 40 gCO₂/kWh) | time: the result comes later, still before 08:00 (5 / 5 `deadline_met`) |
| No LLM summary (`USE_LLM: "0"`) | the biggest single item per night | the short text for the doctor; AHI, severity and events stay the same |
| Train only in a low-carbon window (UC7) | training at the cleanest region / hour | a new model version comes later |
| Per-minute AHI instead of a sleep lab | no EEG, one cheap model per minute | AHI lower than clinical (ucddb025 94 → 54), screening only |

## 3. Measure the missing numbers (on the laptop)

```
source .venv312/bin/activate
pip install codecarbon==3.3.2
python services/model-trainer/train.py --no-db --version co2-check --out /tmp/co2-check.joblib
```
The last lines print `training energy: ... kWh, ... gCO2` (`--out` keeps `models/model.joblib` as it is). Put the gCO₂ in the table.

LLM (needs Ollama: `ollama serve`, `ollama pull llama3.2:1b`): run the compose demo with the LLM on,
`USE_LLM: "1"` in `docker-compose.demo.yml`, then `bash scripts/compose-e2e.sh`, then
```
docker compose exec -T postgres psql -U postgres -d sleep_apnea -c "select night_id, round(gco2::numeric,4) as gco2, round(llm_gco2::numeric,4) as llm_gco2 from results order by created_at desc limit 5"
```

## 4. Limits of these numbers

- Detector and LLM are estimates (power × time × simulated carbon intensity), only training is measured with CodeCarbon.
- The carbon intensity of AT / NO / PL is simulated by the carbon-scheduler, not live data.
- Values of a few milligrams are below what CodeCarbon can measure exactly; we compare orders of size, not decimals.

## 5. Model comparison: accurate model, a small tree, the rule (Aliénor)

`python scripts/compare_models.py --markdown` (≈ 1.5 min, no Kafka, no database; also the workflow
`model-comparison`, which writes the table into the job summary). Same held-out Apnea-ECG minutes as the F1
gate, same feature code as the live detector, the classification timed minute by minute like the detector.
gCO₂ = CPU s × 15 W / 3.6e6 × intensity at 01:00 (NO 40, AT 380, PL 750 gCO₂/kWh, carbon-scheduler curve).
Measured on 28 Nov on a cloud VM (Linux, Python 3.13), so the CPU times are bigger than on the MacBook:

| model | F1 | precision | recall | F1 gate | CPU ms / minute | CPU s / night | gCO₂ / night NO | AT | PL | training CPU s | training gCO₂ (AT) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| accurate (gradient-boosted trees) | 0.906 | 0.850 | 0.971 | pass | 11.556 | 5.2347 | 8.72e-04 | 8.29e-03 | 1.64e-02 | 7.5 | 1.18e-02 |
| small (decision tree, depth 4) | 0.825 | 0.704 | 0.997 | pass | 0.071 | 0.0320 | 5.33e-06 | 5.06e-05 | 9.99e-05 | 0.1 | 1.14e-04 |
| rule (`rule-v1`, fast mode) | 0.832 | 0.714 | 0.996 | pass | 0.001 | 0.0003 | 5.05e-08 | 4.80e-07 | 9.47e-07 | 0.0 | 0 |

Timing night `ucddb010` (453 minutes). The **features** of the night cost 2.5 CPU s (≈ 0.004 g in AT) for all three.

What it shows:
- The rule is about **10 000× cheaper** to classify than the accurate model and needs no training, for 0.074 F1 less.
- A small machine-learning tree is **not** a better fast model: slower than the rule and a little worse (F1 0.825 < 0.832).
  So the fast mode stays a rule (ADR 0003).
- Once the rule runs, the **features** are almost all of the cost of a night: a cheaper fast mode would have to
  compute fewer features (only the SpO₂ drop), not use a cheaper classifier.
- The region matters more than the model for the accurate model: the same night costs about 19× more in PL than in NO.
  Moving the detector to NO (ADR 0004) saves more than switching to the rule in AT.
- Grafana "System health" uses the two numbers of this table: 11.6 ms CPU saved per minute (4.8e-08 kWh) and 0.074 F1
  lost, to show the **CO₂ saved against the F1 lost** live (`carbon:gco2_saved_by_fast:1h`, `detector:f1_expected:1h`).

## 6. Effect of waiting and of moving region (Aliénor)

The carbon-scheduler logs every decision in `carbon_decisions` (pause / resume / move / scale) with the intensity at
that moment. For the same analysis of one night (5.2 CPU s with the accurate model, values from section 5):

| Decision | Intensity before → after (gCO₂/kWh) | gCO₂ of the night before → after |
| --- | --- | --- |
| move AT → NO at 01:00 (NO > 20 % cleaner) | 380 → 40 | 0.0083 → 0.0009 (−89 %) |
| wait in AT from 01:00 (peak) to 07:00 (before 08:00, still accurate) | 380 → 250 | 0.0083 → 0.0055 (−34 %) |
| high carbon close to 08:00: fast rule instead of waiting | 380 | 0.0083 → < 0.000001, F1 0.906 → 0.832 |

Check the real decisions of a demo run:
```
docker compose exec -T postgres psql -U postgres -d sleep_apnea -c "select at, action, region, round(carbon_intensity) as g_kwh, reason from carbon_decisions order by at"
```
With AT / NO / PL the scheduler moves to NO at the start and stays there (NO is always the cleanest), so the demo for
waiting and the fast rule uses `REGIONS=AT,PL`.
