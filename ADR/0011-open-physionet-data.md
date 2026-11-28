# ADR 0011: Open PhysioNet data instead of generated or real patient data

- **Status:** Accepted
- **Date:** 28.11.2026
- **Use cases:** UC1, UC2, UC7

## Context
The model needs nights with SpO₂, airflow and breathing movement **and** scored apnea events, both for
training and for a fair test. The demo needs realistic nights for five patients. We are not allowed to
use real patient data from a hospital (GDPR, no ethics approval for a course project).

## Options
1. **Generated (synthetic) signals:** no privacy problem, but the model would learn our own generator
   and the F1 would mean nothing.
2. **Real data from a sleep lab:** the most realistic, but personal health data (GDPR art. 9), needs
   consent, a contract and an ethics vote.
3. **Open, de-identified research data from PhysioNet:** real recordings, scored by experts, free to
   use for research and teaching under their licence.

## Decision
We use option 3 with two datasets (data/DATA.md):

- **UCDDB** (25 nights, scored apnea / hypopnea events): 20 nights for training, 5 nights for the live demo
  (patients P01–P05).
- **Apnea-ECG** (8 nights with SpO₂ and breathing, every minute labelled): the **held-out test** for F1
  and the F1 gate. They come from another lab and other devices, so the test is not on nights the model
  has seen or on data from the same recorder.

We keep only what a home device measures (SpO₂ 1 Hz, airflow / thorax / abdomen 4 Hz) and the labels.
The demo patients get **invented** age, sex, BMI and history (`09_insert_demo_patients.sql`).

## Consequences
- Our F1 (0.906 accurate, 0.832 rule) is measured on real, independent nights.
- No real person can be found: the recordings are de-identified at the source, and our patient cards are fictional.
- The small `.npz` files (18 MB) are in git, so every build and CI run is repeatable without downloading.
- Limits: few nights, one minute = one label (our AHI is lower than the clinical one, doc/model-limits.md),
  and the datasets are old. We cite PhysioNet and the datasets in DATA.md.
