"""Tests of carbon-scheduler (services/carbon-scheduler/carbon_scheduler.py), no Kafka or database."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import carbon_scheduler as C

NIGHT = datetime(2026, 11, 23, 1, 0, tzinfo=C.TZ)
NOON = NIGHT.replace(hour=13)


def test_daily_curve_per_region():
    assert C.curve("NO", NIGHT) < 50 and C.curve("PL", NOON) > 500
    assert C.curve("AT", NIGHT) > 300 > C.curve("AT", NOON)      # AT is dirty at night only


def test_simulated_values_are_repeatable_and_near_the_curve():
    a, b = C.Simulated(["AT", "NO", "PL"], seed=1), C.Simulated(["AT", "NO", "PL"], seed=1)
    va, vb = a.read(NOON), b.read(NOON)
    assert va == vb
    assert all(abs(va[r] - C.curve(r, NOON)) <= C.curve(r, NOON) * 0.031 for r in va)
    with pytest.raises(ValueError):
        C.Simulated(["DE"])


def test_csv_replay_interpolates_and_wraps_midnight():
    src = C.CsvReplay(Path(C.ROOT / "services/carbon-scheduler/carbon_example.csv"), ["AT", "NO", "PL"])
    assert src.read(NIGHT.replace(hour=2))["AT"] == 350.0               # between 00:00 (370) and 04:00 (330)
    assert src.read(NIGHT.replace(hour=22))["AT"] == 345.0              # 20:00 (320) -> 24:00 (370)


def test_first_step_picks_the_cleanest_region_and_sends():
    s = C.Scheduler()
    msg, dec = s.step({"AT": 250, "NO": 30, "PL": 650}, NIGHT)
    assert (msg["region"], msg["mode"], msg["carbon_intensity"]) == ("NO", "low_carbon", 30)
    C.SIGNAL_SCHEMA.validate(msg)
    assert [d["action"] for d in dec] == ["resume"]


def test_no_message_when_nothing_changed():
    s = C.Scheduler()
    s.step({"AT": 250, "NO": 30}, NIGHT)
    assert s.step({"AT": 255, "NO": 31}, NIGHT + timedelta(minutes=1)) == (None, [])


def test_message_when_intensity_moves_more_than_10_percent():
    s = C.Scheduler()
    s.step({"NO": 30}, NIGHT)
    msg, dec = s.step({"NO": 36}, NIGHT + timedelta(minutes=1))
    assert msg["carbon_intensity"] == 36 and dec == []


def test_high_carbon_when_above_threshold():
    s = C.Scheduler()
    s.step({"AT": 250, "PL": 650}, NIGHT)
    msg, dec = s.step({"AT": 360, "PL": 700}, NIGHT + timedelta(minutes=1))
    assert msg["mode"] == "high_carbon" and dec[0]["action"] == "pause"
    assert "360 > 300" in dec[0]["reason"]
    msg, dec = s.step({"AT": 200, "PL": 700}, NIGHT + timedelta(minutes=2))
    assert msg["mode"] == "low_carbon" and dec[0]["action"] == "resume"


def test_move_only_if_20_percent_cleaner_and_15_minutes_passed():
    s = C.Scheduler()
    s.step({"AT": 200, "PL": 650}, NIGHT)                                 # starts in AT
    assert s.step({"AT": 200, "PL": 170}, NIGHT + timedelta(minutes=20))[0] is None   # only 15 % cleaner
    assert s.region == "AT"
    s2 = C.Scheduler()
    s2.step({"AT": 200, "PL": 650}, NIGHT)
    assert s2.step({"AT": 200, "PL": 100}, NIGHT + timedelta(minutes=10)) == (None, [])   # too soon
    msg, dec = s2.step({"AT": 200, "PL": 100}, NIGHT + timedelta(minutes=16))
    assert msg["region"] == "PL" and dec[0]["action"] == "move"


def test_force_mode():
    s = C.Scheduler(force_mode="high_carbon")
    msg, dec = s.step({"NO": 30}, NIGHT)
    assert msg["mode"] == "high_carbon" and "FORCE_MODE" in dec[0]["reason"]
    with pytest.raises(ValueError):
        C.Scheduler(force_mode="green")


def test_sim_clock_speed():
    t = [100.0]
    clock = C.SimClock("22:00", speed=60, real=lambda: t[0])
    assert clock.now().strftime("%H:%M") == "22:00"
    t[0] += 90                                                             # 90 s real = 90 min simulated
    assert clock.now().strftime("%H:%M") == "23:30"


def test_loop_sends_and_logs():
    class P:
        sent = []

        def produce(self, topic, key, value):
            self.sent.append((topic, key, json.loads(value)))

        def flush(self, t):
            return 0

    class DB:
        rows = []

        def insert(self, d, at):
            self.rows.append(d["action"])

    class Clock:
        def now(self):
            return NIGHT

    n = [0]

    def stop():
        n[0] += 1
        return n[0] > 3

    p, db = P(), DB()
    C.run(p, C.Simulated(["AT", "NO", "PL"]), C.Scheduler(), Clock(), db, stop, sleep=lambda s: None)
    assert p.sent[0][0] == "carbon-signal" and p.sent[0][1] == "NO" and db.rows == ["resume"]


# ---------------------------------------------------------------- Kubernetes (step 6, ADR 0004)
class FakeKube:
    def __init__(self, fail=0):
        self.deployments, self.hpas, self.fail = [], [], fail

    def patch_deployment(self, body):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("API server not reachable")
        self.deployments.append(body)

    def patch_hpa(self, body):
        self.hpas.append(body)


def region_of(body):
    term = body["spec"]["template"]["spec"]["affinity"]["nodeAffinity"][
        "preferredDuringSchedulingIgnoredDuringExecution"]
    assert len(term) == 1 and term[0]["weight"] == 100
    return term[0]["preference"]["matchExpressions"][0]["values"]


def test_affinity_patch_prefers_one_region():
    assert region_of(C.affinity_patch("NO")) == ["NO"]
    assert C.affinity_patch("PL")["spec"]["template"]["spec"]["affinity"]["nodeAffinity"][
        "preferredDuringSchedulingIgnoredDuringExecution"][0]["preference"]["matchExpressions"][0]["key"] == "region"


def test_max_pods_follow_the_mode():
    assert C.max_pods(C.LOW, low=3, high=1) == 3 and C.max_pods(C.HIGH, low=3, high=1) == 1
    assert C.hpa_patch(1) == {"spec": {"maxReplicas": 1}}


def test_reconcile_patches_only_on_change():
    s, kube, applied = C.Scheduler(threshold=300), FakeKube(), {}
    s.step({"AT": 380.0, "NO": 30.0}, NIGHT)                                # NO, low_carbon
    rows = C.reconcile(s, kube, applied)
    assert [region_of(b) for b in kube.deployments] == [["NO"]]
    assert kube.hpas == [{"spec": {"maxReplicas": C.MAX_PODS_LOW}}]
    assert [r["action"] for r in rows] == ["scale"]
    assert C.reconcile(s, kube, applied) == [] and len(kube.deployments) == 1   # nothing changed


def test_reconcile_scales_down_in_high_carbon():
    s, kube, applied = C.Scheduler(threshold=300, force_mode=C.HIGH), FakeKube(), {}
    s.step({"AT": 380.0, "PL": 700.0}, NIGHT)
    rows = C.reconcile(s, kube, applied)
    assert kube.hpas[-1] == {"spec": {"maxReplicas": C.MAX_PODS_HIGH}}
    assert "high_carbon" in rows[0]["reason"] and applied == {"region": "AT", "max_pods": C.MAX_PODS_HIGH}


def test_failed_move_is_tried_again():
    s, kube, applied = C.Scheduler(threshold=300), FakeKube(fail=1), {}
    s.step({"AT": 380.0, "NO": 30.0}, NIGHT)
    C.reconcile(s, kube, applied)
    assert kube.deployments == [] and "region" not in applied
    C.reconcile(s, kube, applied)
    assert [region_of(b) for b in kube.deployments] == [["NO"]]


def test_loop_moves_and_logs_scale():
    class P:
        def produce(self, topic, key, value):
            pass

        def flush(self, t):
            return 0

    class DB:
        rows = []

        def insert(self, d, at):
            self.rows.append((d["action"], d["carbon_intensity"]))

    class Clock:
        def now(self):
            return NIGHT

    n = [0]

    def stop():
        n[0] += 1
        return n[0] > 2

    db, kube = DB(), FakeKube()
    C.run(P(), C.Simulated(["AT", "NO", "PL"]), C.Scheduler(), Clock(), db, stop, sleep=lambda s: None, kube=kube)
    assert [a for a, _ in db.rows] == ["resume", "scale"]
    assert all(v is not None for _, v in db.rows)                # scale row gets the intensity too
    assert [region_of(b) for b in kube.deployments] == [["NO"]]


# ---------------------------------------------------------------- training in a low-carbon window (ADR 0005)
UTC_NOW = datetime(2026, 11, 29, 3, 0, tzinfo=timezone.utc)


def test_training_due_only_in_low_carbon_after_a_week():
    week_ago = UTC_NOW - timedelta(days=7)
    assert C.training_due(C.LOW, week_ago, None, UTC_NOW, every_days=7)
    assert C.training_due(C.LOW, None, None, UTC_NOW, every_days=7)                # no model yet
    assert not C.training_due(C.HIGH, week_ago, None, UTC_NOW, every_days=7)       # dirty electricity
    assert not C.training_due(C.LOW, UTC_NOW - timedelta(days=2), None, UTC_NOW, every_days=7)
    assert not C.training_due(C.LOW, week_ago, UTC_NOW - timedelta(hours=1), UTC_NOW,
                              every_days=7, retry_h=6)                             # just started one
    assert not C.training_due(C.LOW, None, None, UTC_NOW, every_days=0)            # switched off


def test_trainer_job_is_made_from_the_cronjob():
    spec = {"template": {"spec": {"containers": [{"name": "model-trainer"}]}}}
    job = C.trainer_job("model-trainer", "uid-1", spec, UTC_NOW)
    assert job["kind"] == "Job" and job["spec"] == spec
    assert job["metadata"]["name"] == "model-trainer-carbon-20261129-030000"
    assert job["metadata"]["ownerReferences"][0] == {"apiVersion": "batch/v1", "kind": "CronJob",
                                                     "name": "model-trainer", "uid": "uid-1", "controller": True}
    assert job["metadata"]["labels"]["app"] == "model-trainer"


class TrainKube:
    def __init__(self, fail=False):
        self.started, self.fail = [], fail

    def start_training(self, now):
        if self.fail:
            raise RuntimeError("API server not reachable")
        self.started.append(now)
        return f"job-{len(self.started)}"


def test_maybe_train_starts_one_job_in_low_carbon():
    s, kube, state = C.Scheduler(threshold=300), TrainKube(), {}
    s.step({"AT": 380.0, "NO": 30.0}, NIGHT)                                # NO, low_carbon
    old = lambda: UTC_NOW - timedelta(days=8)                               # noqa: E731
    assert C.maybe_train(s, kube, old, state, UTC_NOW) == "job-1"
    later = UTC_NOW + timedelta(seconds=C.TRAIN_CHECK_S + 1)
    assert C.maybe_train(s, kube, old, state, later) is None and len(kube.started) == 1   # not twice


def test_maybe_train_waits_in_high_carbon_and_after_an_error():
    s = C.Scheduler(threshold=300, force_mode=C.HIGH)
    s.step({"AT": 380.0, "PL": 700.0}, NIGHT)
    assert C.maybe_train(s, TrainKube(), lambda: None, {}, UTC_NOW) is None
    s2, state = C.Scheduler(threshold=300), {}
    s2.step({"AT": 380.0, "NO": 30.0}, NIGHT)
    assert C.maybe_train(s2, TrainKube(fail=True), lambda: None, state, UTC_NOW) is None
    assert "started" not in state                                           # tried again next check
