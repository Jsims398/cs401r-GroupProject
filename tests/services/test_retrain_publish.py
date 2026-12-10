"""Publishing an approved model to phones (services/retrain/publish.py)."""
import datetime as dt
import io
import json
import tarfile

import boto3
import pytest
from moto import mock_aws

from retrain import publish
from tests.services.retrain_fakes import ARTIFACTS, FakeLambda, FakeSageMaker, FakeSNS, tar_bytes

GROUP = "proj-dev-ear"
NOW = dt.datetime(2026, 12, 8, 12, 0, 0, tzinfo=dt.timezone.utc)
SPEC = {"model_name": "ear_cnn", "version": "1.0", "release_version": "baseline-1",
        "classes": ["AOM", "Cerumen", "COM", "Myringosclerosis", "Normal"], "num_classes": 5}


@pytest.fixture
def env():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=ARTIFACTS)
        # What phones get today.
        live = tar_bytes({"ear_cnn.onnx": b"old", "ear_cnn_spec.json": json.dumps(SPEC).encode()}, "w:bz2")
        s3.put_object(Bucket=ARTIFACTS, Key="models/ear/2026-12-04/ear-2026-12-04.tar.bz2", Body=live)
        s3.put_object(Bucket=ARTIFACTS, Key="models/ear/2026-12-04/publish.json", Body=b"{}")
        s3.put_object(Bucket=ARTIFACTS, Key="models/ear/current.json", Body=json.dumps(
            {"modality": "ear", "version": "2026-12-04", "bundle": "ear-2026-12-04.tar.bz2"}).encode())
        deps = publish.Deps(s3=s3, sm=FakeSageMaker(), sns=FakeSNS(), artifacts_bucket=ARTIFACTS,
                            groups=frozenset({GROUP, "proj-dev-skin"}), mode="pointer",
                            topic_arn="arn:topic", now=lambda: NOW)
        yield deps


def candidate(env, spec=None, meta=None, status="Approved", key="models/ear/runs/exec1/output/model.tar.gz"):
    model = tar_bytes({
        "ear_cnn.onnx": b"new", "ear_cnn.onnx.data": b"weights",
        "ear_cnn_spec.json": json.dumps(spec or SPEC).encode(),
        "weights.pth": b"pt", "train_history.json": b"{}", "plots/loss.png": b"png",
    }, "w:gz")
    env.s3.put_object(Bucket=ARTIFACTS, Key=key, Body=model)
    metadata = {"source": "pipeline", "modality": "ear", **(meta or {})}
    return env.sm.add_package(GROUP, 3, status, metadata, f"s3://{ARTIFACTS}/{key}")


def event(env, arn):
    pkg = env.sm.packages[arn]
    return {"detail": {k: pkg[k] for k in ("ModelPackageArn", "ModelPackageGroupName", "ModelApprovalStatus",
                                           "ModelPackageStatus")}}


def read_json(env, key):
    return json.loads(env.s3.get_object(Bucket=ARTIFACTS, Key=key)["Body"].read())


def test_publishes_bundle_record_and_pointer(env):
    arn = candidate(env)
    result = publish.handler(event(env, arn), None, env)
    assert result["published"] and result["version"] == "2026-12-08" and result["replaced_version"] == "2026-12-04"

    pointer = read_json(env, "models/ear/current.json")
    record = read_json(env, "models/ear/2026-12-08/publish.json")
    assert pointer["version"] == "2026-12-08" and pointer["sha256"] == record["sha256"]
    assert record["files"] == ["ear_cnn.onnx", "ear_cnn.onnx.data", "ear_cnn_spec.json"]

    bundle = env.s3.get_object(Bucket=ARTIFACTS, Key="models/ear/2026-12-08/ear-2026-12-08.tar.bz2")["Body"].read()
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:bz2") as tar:
        assert sorted(tar.getnames()) == record["files"]
        spec = json.loads(tar.extractfile("ear_cnn_spec.json").read())
    assert spec["release_version"] == "3"          # the package version names the model in label.json

    meta = env.sm.packages[arn]["CustomerMetadataProperties"]
    assert meta["published_version"] == "2026-12-08" and meta["replaced_version"] == "2026-12-04"
    assert "--rollback ear 2026-12-04" in env.sns.messages[-1][1]


def test_second_event_for_same_package_is_skipped(env):
    arn = candidate(env)
    publish.handler(event(env, arn), None, env)
    again = publish.handler(event(env, arn), None, env)
    assert again == {"published": False, "reason": "already published as 2026-12-08"}


def test_same_day_publish_gets_revision(env):
    env.s3.put_object(Bucket=ARTIFACTS, Key="models/ear/2026-12-08/publish.json", Body=b"{}")
    assert publish.handler(event(env, candidate(env)), None, env)["version"] == "2026-12-08.2"


@pytest.mark.parametrize("kwargs, reason", [
    ({"status": "PendingManualApproval"}, "status PendingManualApproval"),
    ({"meta": {"source": "app"}}, "not a pipeline-trained model"),
    ({"meta": {"stage": "retired"}}, "stage is retired"),
])
def test_skips_without_touching_phones(env, kwargs, reason):
    arn = candidate(env, **kwargs)
    result = publish.handler(event(env, arn), None, env)
    assert not result["published"] and reason in result["reason"]
    assert read_json(env, "models/ear/current.json")["version"] == "2026-12-04"


def test_changed_classes_block_and_notify(env):
    arn = candidate(env, spec={**SPEC, "classes": ["AOM", "Normal"], "num_classes": 2})
    result = publish.handler(event(env, arn), None, env)
    assert result["blocked"] and "classes" in result["reason"]
    assert read_json(env, "models/ear/current.json")["version"] == "2026-12-04"
    assert "NOT published" in env.sns.messages[-1][0]


def test_model_outside_models_prefix_is_blocked(env):
    arn = candidate(env, key="models/baseline/ear/x/model.tar.gz")
    assert publish.handler(event(env, arn), None, env)["blocked"]


def test_stage_mode_leaves_pointer_alone(env):
    env.mode = "stage"
    result = publish.handler(event(env, candidate(env)), None, env)
    assert result["staged"] and not result["published"]
    assert read_json(env, "models/ear/current.json")["version"] == "2026-12-04"
    assert read_json(env, "models/ear/2026-12-08/publish.json")["version"] == "2026-12-08"
    assert "--rollback ear 2026-12-08" in env.sns.messages[-1][1]


def test_off_mode_writes_nothing(env):
    env.mode = "off"
    result = publish.handler(event(env, candidate(env)), None, env)
    assert result["would_publish"] == "3"
    keys = [o["Key"] for o in env.s3.list_objects_v2(Bucket=ARTIFACTS, Prefix="models/ear/2026-12-08")
            .get("Contents", [])]
    assert keys == []


def test_concurrent_invocation_loses_the_lock(env):
    arn = candidate(env)
    env.s3.put_object(Bucket=ARTIFACTS, Key="models/ear/_publish-locks/3", Body=b"")
    result = publish.handler(event(env, arn), None, env)
    assert result == {"published": False, "reason": "another invocation is publishing this package"}


ADMIN = "proj-dev-model-admin"


def shadow_env(env, lam=None):
    env.mode = "shadow"
    env.lam = lam or FakeLambda({"ok": True, "trials": ["baseline-1#old"]})
    env.admin_function = ADMIN
    return env


def test_shadow_mode_stages_bundle_and_calls_publish_shadow(env):
    shadow_env(env)
    arn = candidate(env)
    result = publish.handler(event(env, arn), None, env)

    assert read_json(env, "models/ear/2026-12-08/publish.json")["version"] == "2026-12-08"
    assert read_json(env, "models/ear/current.json")["version"] == "2026-12-04"   # phones unchanged
    assert env.lam.calls == [{"FunctionName": ADMIN, "InvocationType": "RequestResponse",
                              "Payload": {"action": "publish_shadow", "modality": "ear",
                                          "version": "2026-12-08"}}]
    assert result == {"published": False, "staged": True, "shadow": True, "version": "2026-12-08",
                      "package_version": "3", "replaced_version": "2026-12-04"}
    assert env.sm.packages[arn]["CustomerMetadataProperties"]["published_mode"] == "shadow"
    subject, body = env.sns.messages[-1]
    assert subject == "DxAI shadow trial started: ear 2026-12-08"
    assert "baseline-1#old" in body
    assert '"action":"promote"' in body and '"action":"retire"' in body
    assert f"--function-name {ADMIN}" in body


def test_shadow_mode_admin_error_raises_and_emails_failure(env):
    shadow_env(env, FakeLambda({"errorMessage": "boom"}, function_error="Unhandled"))
    arn = candidate(env)
    with pytest.raises(RuntimeError, match="boom"):
        publish.handler(event(env, arn), None, env)
    assert env.sns.messages[-1][0] == "DxAI model publish FAILED"
    keys = [o["Key"] for o in env.s3.list_objects_v2(Bucket=ARTIFACTS, Prefix="models/ear/_publish-locks/")
            .get("Contents", [])]
    assert keys == []


def test_shadow_mode_admin_ok_false_raises(env):
    shadow_env(env, FakeLambda({"ok": False}))
    with pytest.raises(RuntimeError):
        publish.handler(event(env, candidate(env)), None, env)


def test_publish_mode_shadow_is_accepted_by_default_deps(monkeypatch):
    monkeypatch.setenv("PUBLISH_MODE", "shadow")
    monkeypatch.setenv("ARTIFACTS_BUCKET", ARTIFACTS)
    monkeypatch.setenv("MODEL_ADMIN_FUNCTION", ADMIN)
    monkeypatch.setenv("AWS_REGION", "us-east-2")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    deps = publish.default_deps()
    assert deps.mode == "shadow" and deps.admin_function == ADMIN and deps.lam is not None
    assert "shadow" in publish.MODES
