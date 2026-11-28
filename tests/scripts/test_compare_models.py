"""Tests of scripts/compare_models.py without training (the formulas and the output)."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("sklearn")
ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("compare_models", ROOT / "scripts" / "compare_models.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)


def model(name, f1, cpu_s):
    return {"name": name, "kind": name, "f1": f1, "precision": f1, "recall": 1.0, "passes_gate": f1 >= 0.8,
            "night_cpu_s": cpu_s, "per_minute_ms": cpu_s, "night_gco2": {r: M.gco2(cpu_s, i) for r, i in M.INTENSITY.items()},
            "train_cpu_s": 1.0, "train_gco2_AT": 0.0}


RESULT = {"models": [model("accurate", 0.906, 5.0), model("small", 0.825, 0.03), model("rule", 0.832, 0.0003)],
          "night_minutes": 500, "cpu_watts": 15.0, "test_minutes": 3875, "timing_night": "ucddb010",
          "features_cpu_s": 2.5}


def test_gco2_same_formula_as_the_detector():
    # 1 CPU hour at 15 W = 0.015 kWh, at 400 g/kWh = 6 g
    assert M.gco2(3600, 400, watts=15) == pytest.approx(6.0)


def test_rule_needs_no_training_and_matches_fast_model():
    import fast_model as FM
    rule = M.Rule()
    assert rule.fit(None, None) is rule
    rows = [{"spo2_drop": 4.0, "prev_spo2_drop": 0.0}, {"spo2_drop": 0.0, "prev_spo2_drop": 0.0}]
    assert list(rule.predict_rows(rows)) == [1, 0]
    assert rule.predict_one(rows[0]) == FM.predict(rows[0])


def test_savings_accurate_to_rule():
    s = M.savings(RESULT)
    assert s["f1_lost"] == pytest.approx(0.074)
    assert s["saved_cpu_s_per_minute"] == pytest.approx((5.0 - 0.0003) / 500)
    assert s["saved_kwh_per_minute"] == pytest.approx(s["saved_cpu_s_per_minute"] * 15 / 3.6e6)


def test_table_has_every_model_and_markdown():
    text = M.table(RESULT, markdown=True)
    assert text.startswith("| model | F1 |") and text.count("\n| ") == 3      # 3 model rows
    for name in ("accurate", "small", "rule"):
        assert f"| {name} |" in text
    assert "rule" in M.table(RESULT) and "features of the night" in M.table(RESULT)
