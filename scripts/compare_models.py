"""Model comparison for the sustainability trade-offs (doc/co2-tradeoffs.md). Owner: Aliénor.

    python scripts/compare_models.py                  # table in the terminal
    python scripts/compare_models.py --markdown       # same table as Markdown (for the doc)
    python scripts/compare_models.py --json out.json  # numbers for Grafana (monitoring/)

Compares three ways to find apnea minutes, on the SAME held-out Apnea-ECG nights as
services/model-trainer/train.py evaluate() (split = test) and with the SAME feature code
as the live apnea-detector (services/common/features.py, ADR 0008):

  accurate   gradient-boosted trees, the model of the apnea-detector in low_carbon (train.py)
  small      one decision tree with depth 4: a "fast" machine-learning model we could train
  rule       rule-v1, SpO2 drop >= 3 % (services/common/fast_model.py), used in high_carbon

For each one:
  * F1, precision, recall on the held-out minutes
  * CPU time of the CLASSIFICATION of one night, minute by minute like the live detector
    (the features cost the same for all three and are shown on their own line)
  * gCO2 of that CPU time = CPU s x CPU_WATTS / 3.6e6 x carbon intensity, for the simulated
    intensity at 01:00 in AT / NO / PL (carbon-scheduler daily curve), same formula as the detector
  * the CPU time and gCO2 of the training (0 for the rule)

The CPU time is measured on THIS machine; compare the orders of size, not the decimals.
No Kafka, no database. Takes about a minute (the accurate model is trained once).
"""

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
from sklearn.metrics import f1_score, precision_score, recall_score
from sklearn.tree import DecisionTreeClassifier

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "common"))
sys.path.insert(0, str(ROOT / "services" / "model-trainer"))
import fast_model as FM  # noqa: E402
import features as F  # noqa: E402
import train as T  # noqa: E402

CPU_WATTS = 15.0                     # same default as the apnea-detector (CPU_WATTS)
# simulated intensity at 01:00 (carbon-scheduler PROFILES: mean + swing at the night peak)
INTENSITY = {"AT": 380.0, "NO": 40.0, "PL": 750.0}
F1_GATE = 0.80


# ------------------------------------------------------------------ the three candidates
class Rule:
    name, kind = "rule", "rule-v1 (fast mode)"

    def fit(self, X, y):
        return self

    def predict_rows(self, rows):
        return np.array([FM.predict(r)[0] != FM.NORMAL for r in rows], dtype=int)

    def predict_one(self, row):
        return FM.predict(row)


class Sklearn:
    def __init__(self, name, kind, model):
        self.name, self.kind, self.model = name, kind, model

    def fit(self, X, y):
        self.model.fit(X, y)
        return self

    def predict_rows(self, rows):
        X = np.vstack([F.to_vector(r) for r in rows])
        return (self.model.predict(X) != T.TRAIN_LABEL["normal"]).astype(int)

    def predict_one(self, row):
        # like the live detector: one minute at a time (predict_proba of a 1-row array)
        return self.model.predict_proba(F.to_vector(row).reshape(1, -1))[0]


def candidates(seed=0):
    return [Sklearn("accurate", "gradient-boosted trees (low_carbon)", T.make_model("accurate", seed)),
            Sklearn("small", "decision tree, depth 4", DecisionTreeClassifier(
                max_depth=4, class_weight="balanced", random_state=seed)),
            Rule()]


# ------------------------------------------------------------------ data
def night_rows(data_dir, night_id):
    """All minutes of one night as feature dicts, computed causally like the live detector."""
    sig = np.load(Path(data_dir) / "signals" / f"{night_id}.npz")
    nf, rows = F.NightFeatures(), []
    for m in range(len(sig["spo2"]) // 60):
        s1, s4 = slice(m * 60, (m + 1) * 60), slice(m * 240, (m + 1) * 240)
        rows.append(nf.add_minute(sig["spo2"][s1].astype(np.float32), sig["flow"][s4].astype(np.float32),
                                  sig["thorax"][s4].astype(np.float32), sig["abdomen"][s4].astype(np.float32)))
    return rows


def labelled(rows, minute_labels, mapping):
    keep, y = [], []
    for m, row in enumerate(rows):
        event, usable = minute_labels.get(m, ("unknown", False))
        if usable and event in mapping:
            keep.append(row)
            y.append(mapping[event])
    return keep, np.array(y, dtype=np.int64)


def scores(y_true, y_pred):
    kw = dict(zero_division=0)
    return {"f1": float(f1_score(y_true, y_pred, **kw)),
            "precision": float(precision_score(y_true, y_pred, **kw)),
            "recall": float(recall_score(y_true, y_pred, **kw))}


def gco2(cpu_s, intensity, watts=CPU_WATTS):
    return cpu_s * watts / 3.6e6 * intensity


def cpu_time(fn, repeat=3):
    """Best of `repeat` runs, CPU seconds of the whole process (all threads: the trees use several), not wall time."""
    best = math.inf
    for _ in range(repeat):
        t0 = time.process_time()
        fn()
        best = min(best, time.process_time() - t0)
    return best


# ------------------------------------------------------------------ comparison
def compare(data_dir=T.DEFAULT_DATA, seed=0, timing_night=None, repeat=3):
    splits = T.load_splits(data_dir)
    labels = T.load_labels(data_dir)
    train = sorted(n for n, s in splits.items() if s == "train")
    test = sorted(n for n, s in splits.items() if s == "test")
    demo = sorted(n for n, s in splits.items() if s == "demo")
    timing_night = timing_night or (demo[0] if demo else test[0])

    X_train, y_train = T.build_set(data_dir, train, labels, T.TRAIN_LABEL)
    test_rows, y_test = [], []
    for n in test:
        rows, y = labelled(night_rows(data_dir, n), labels.get(n, {}), T.TEST_LABEL)
        test_rows += rows
        y_test.append(y)
    y_test = np.concatenate(y_test)

    # one night minute by minute: the features once (same for everybody), then each model
    feat_s = cpu_time(lambda: night_rows(data_dir, timing_night), repeat=1)
    night = night_rows(data_dir, timing_night)

    out = {"test_minutes": int(len(y_test)), "train_minutes": int(len(y_train)),
           "timing_night": timing_night, "night_minutes": len(night), "cpu_watts": CPU_WATTS,
           "intensity": INTENSITY, "features_cpu_s": feat_s, "f1_gate": F1_GATE, "models": []}
    for c in candidates(seed):
        train_s = cpu_time(lambda: c.fit(X_train, y_train), repeat=1)
        s = scores(y_test, c.predict_rows(test_rows))
        infer_s = cpu_time(lambda: [c.predict_one(r) for r in night], repeat=repeat)
        out["models"].append({
            "name": c.name, "kind": c.kind, **s, "passes_gate": s["f1"] >= F1_GATE,
            "night_cpu_s": infer_s, "per_minute_ms": 1000 * infer_s / max(1, len(night)),
            "night_gco2": {r: gco2(infer_s, i) for r, i in INTENSITY.items()},
            "train_cpu_s": 0.0 if c.name == "rule" else train_s,
            "train_gco2_AT": 0.0 if c.name == "rule" else gco2(train_s, INTENSITY["AT"]),
        })
    return out


def savings(result):
    """What switching accurate -> rule saves per analysed minute and costs in F1.
    These two numbers are the constants of the Grafana panel "CO2 saved vs F1 lost"."""
    m = {x["name"]: x for x in result["models"]}
    acc, rule = m["accurate"], m["rule"]
    saved_cpu_s_per_min = max(0.0, (acc["night_cpu_s"] - rule["night_cpu_s"]) / result["night_minutes"])
    return {"saved_cpu_s_per_minute": saved_cpu_s_per_min,
            "saved_kwh_per_minute": saved_cpu_s_per_min * result["cpu_watts"] / 3.6e6,
            "f1_lost": acc["f1"] - rule["f1"]}


# ------------------------------------------------------------------ output
def table(result, markdown=False):
    head = ["model", "F1", "precision", "recall", "F1 gate", "CPU ms / minute", "CPU s / night",
            "gCO2 / night NO", "AT", "PL", "training CPU s", "training gCO2 (AT)"]
    rows = []
    for x in result["models"]:
        g = x["night_gco2"]
        rows.append([x["name"], f"{x['f1']:.3f}", f"{x['precision']:.3f}", f"{x['recall']:.3f}",
                     "pass" if x["passes_gate"] else "fail", f"{x['per_minute_ms']:.3f}",
                     f"{x['night_cpu_s']:.4f}", f"{g['NO']:.2e}", f"{g['AT']:.2e}", f"{g['PL']:.2e}",
                     f"{x['train_cpu_s']:.1f}", f"{x['train_gco2_AT']:.2e}"])
    feat = result["features_cpu_s"]
    note = (f"features of the night (same for all three): {feat:.3f} CPU s = "
            f"{gco2(feat, INTENSITY['AT']):.2e} gCO2 in AT")
    info = (f"held-out Apnea-ECG: {result['test_minutes']} minutes; timing night "
            f"{result['timing_night']} ({result['night_minutes']} minutes); CPU_WATTS {result['cpu_watts']:g}; "
            f"intensity at 01:00 NO {INTENSITY['NO']:g}, AT {INTENSITY['AT']:g}, PL {INTENSITY['PL']:g} gCO2/kWh")
    if markdown:
        lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        lines += ["| " + " | ".join(r) + " |" for r in rows]
        return "\n".join(lines + ["", info, "", note])
    widths = [max(len(str(r[i])) for r in [head] + rows) for i in range(len(head))]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    return "\n".join([fmt.format(*head)] + [fmt.format(*r) for r in rows] + ["", info, note])


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="F1, run time and gCO2 of the accurate model, a small tree and the rule.")
    p.add_argument("--data-dir", default=str(T.DEFAULT_DATA))
    p.add_argument("--night", help="night used for the timing (default: the first demo night)")
    p.add_argument("--repeat", type=int, default=3, help="timing runs, the best one counts")
    p.add_argument("--markdown", action="store_true")
    p.add_argument("--json", help="also write all numbers to this JSON file")
    return p.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    result = compare(Path(a.data_dir), timing_night=a.night, repeat=a.repeat)
    result["accurate_to_rule"] = savings(result)
    print(table(result, a.markdown))
    s = result["accurate_to_rule"]
    print(f"\naccurate -> rule: saves {s['saved_cpu_s_per_minute'] * 1000:.3f} CPU ms "
          f"({s['saved_kwh_per_minute']:.2e} kWh) per minute, loses {s['f1_lost']:.3f} F1")
    if a.json:
        Path(a.json).write_text(json.dumps(result, indent=2))
        print(f"saved {a.json}")
    return result


if __name__ == "__main__":
    main()
