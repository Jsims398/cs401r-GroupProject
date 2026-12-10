"""When retraining starts (services/retrain/trigger.py)."""
import datetime as dt

import boto3
import pytest
from moto import mock_aws

from retrain import feedback, trigger
from tests.services.retrain_fakes import DATA, PREFIX, FakeSageMaker, FakeSNS, put_exam

NOW = dt.datetime(2026, 12, 8, 12, 0, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def env():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=DATA)
        sm, sns = FakeSageMaker(), FakeSNS()
        deps = trigger.Deps(s3=s3, sm=sm, sns=sns, data_bucket=DATA, prefix=PREFIX, modalities=("ear", "skin"),
                            threshold=3, start_pipelines=True, topic_arn="arn:topic", now=lambda: NOW)
        yield deps


def add_exams(deps, modality, n, start=0):
    for i in range(start, start + n):
        put_exam(deps.s3, modality, f"{modality}{i}", truth="AOM" if modality == "ear" else "NV")


def test_waits_below_threshold(env):
    env.sm.pipelines[f"{PREFIX}-ear"] = []
    add_exams(env, "ear", 2)
    result = trigger.handler({}, None, env)
    assert result["ear"]["action"] == "wait" and result["ear"]["new"] == 2
    assert env.sm.started == []


def test_starts_at_threshold_with_snapshot_and_marker(env):
    env.sm.pipelines[f"{PREFIX}-ear"] = []
    add_exams(env, "ear", 3)
    result = trigger.handler({}, None, env)["ear"]
    assert result["action"] == "started"
    call = env.sm.started[0]
    assert call["PipelineName"] == f"{PREFIX}-ear"
    assert call["PipelineParameters"] == [{"Name": "FeedbackSnapshotUri", "Value": result["snapshot"]}]
    assert len(call["ClientRequestToken"]) >= 32
    assert feedback.last_started_snapshot(env.s3, DATA, "ear")[1] == {"ear0", "ear1", "ear2"}
    assert env.sns.messages and "started" in env.sns.messages[0][0]

    # The same exams never count twice; only labels after the snapshot do.
    env.sm.pipelines[f"{PREFIX}-ear"] = ["Succeeded"]
    again = trigger.handler({}, None, env)["ear"]
    assert again["action"] == "wait" and again["new"] == 0
    add_exams(env, "ear", 3, start=3)
    env.now = lambda: NOW + dt.timedelta(hours=1)
    assert trigger.handler({}, None, env)["ear"]["action"] == "started"
    assert len(env.sm.started) == 2


@pytest.mark.parametrize("setup, action", [
    (lambda d: None, "no_pipeline"),
    (lambda d: d.sm.add_package(f"{PREFIX}-ear", 2, "PendingManualApproval", {}, "s3://x/y"), "candidate_in_review"),
    (lambda d: d.sm.pipelines.update({f"{PREFIX}-skin": ["Executing"]}), "gpu_busy"),
])
def test_blockers(env, setup, action):
    if action != "no_pipeline":
        env.sm.pipelines[f"{PREFIX}-ear"] = []
    setup(env)
    add_exams(env, "ear", 3)
    assert trigger.handler({}, None, env)["ear"]["action"] == action
    assert env.sm.started == []
    assert feedback.last_started_snapshot(env.s3, DATA, "ear") == (None, set())


def test_dry_run_writes_nothing(env):
    env.start_pipelines = False
    env.sm.pipelines[f"{PREFIX}-ear"] = []
    add_exams(env, "ear", 3)
    assert trigger.handler({}, None, env)["ear"]["action"] == "dry_run"
    assert "Contents" not in env.s3.list_objects_v2(Bucket=DATA, Prefix="datasets/")


def test_only_one_pipeline_per_run(env):
    for m in ("ear", "skin"):
        env.sm.pipelines[f"{PREFIX}-{m}"] = []
        add_exams(env, m, 3)
    result = trigger.handler({}, None, env)
    assert [result[m]["action"] for m in ("ear", "skin")] == ["started", "gpu_busy"]


def test_one_modality_error_does_not_stop_others(env, monkeypatch):
    env.sm.pipelines[f"{PREFIX}-skin"] = []
    add_exams(env, "skin", 3)
    real = feedback.usable_cases

    def broken(s3, bucket, modality, sources):
        if modality == "ear":
            raise RuntimeError("boom")
        return real(s3, bucket, modality, sources)

    monkeypatch.setattr(feedback, "usable_cases", broken)
    result = trigger.handler({}, None, env)
    assert result["ear"]["action"] == "error" and result["skin"]["action"] == "started"
    assert any("failed" in s for s, _ in env.sns.messages)
