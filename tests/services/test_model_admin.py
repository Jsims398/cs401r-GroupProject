import json

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from model_admin.handler import Deps, handler
from tests.services.conftest import put_rows, status

BUCKET = "artifacts"
NOW = 1796600000000


@pytest.fixture
def deps():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        t = ddb.create_table(
            TableName="trials", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "modality", "KeyType": "HASH"}, {"AttributeName": "pair", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "modality", "AttributeType": "S"},
                                  {"AttributeName": "pair", "AttributeType": "S"}],
        )
        yield Deps(s3=s3, bucket=BUCKET, trials=t, now_ms=lambda: NOW)


def put_json(deps, key, body):
    deps.s3.put_object(Bucket=deps.bucket, Key=key, Body=json.dumps(body).encode())


def read_json(deps, key):
    return json.loads(deps.s3.get_object(Bucket=deps.bucket, Key=key)["Body"].read())


def exists(deps, key):
    try:
        deps.s3.head_object(Bucket=deps.bucket, Key=key)
        return True
    except ClientError:
        return False


def pointer(m, v, spec="2.0", published=1796000000000):
    return {"modality": m, "version": v, "publishedAt": published, "specVersion": spec,
            "sizeBytes": 10, "sha256": "ab" * 32, "bundle": f"{m}-{v}.tar.bz2", "files": ["a.onnx"]}


def seed_publish(deps, m, v, spec="2.0"):
    rec = pointer(m, v, spec)
    for k in ("modality", "publishedAt"):
        rec.pop(k)
    put_json(deps, f"models/{m}/{v}/publish.json", rec)


def seed_current(deps, m, spec="2.0"):
    put_json(deps, f"models/{m}/current.json", pointer(m, "2026-11-01", spec))


def seed_shadow(deps, m, v, published=1796000000000):
    put_json(deps, f"models/{m}/shadow.json", pointer(m, v, published=published))


def ev(action, version, modality="heart"):
    return {"action": action, "modality": modality, "version": version}


def test_publish_shadow_writes_pointer_and_supersedes(deps):
    seed_publish(deps, "heart", "2026-12-08"); put_rows(deps.trials, "heart", {"baseline-1#old": "open"})
    r = handler(ev("publish_shadow", "2026-12-08"), None, deps)
    p = read_json(deps, "models/heart/shadow.json")
    assert p["version"] == "2026-12-08" and p["publishedAt"] == 1796600000000
    assert p["bundle"] == "heart-2026-12-08.tar.bz2" and p["files"] == ["a.onnx"]
    assert r["trials"] == ["baseline-1#old"]
    assert r["publishedAt"] == NOW


def test_publish_shadow_unknown_version_changes_nothing(deps):
    with pytest.raises(ValueError, match="not published"):
        handler(ev("publish_shadow", "2099-01-01"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")


def test_publish_shadow_spec_mismatch_refused(deps):
    seed_current(deps, "heart", spec="2.0"); seed_publish(deps, "heart", "2026-12-08", spec="3.0")
    with pytest.raises(ValueError, match="specVersion"):
        handler(ev("publish_shadow", "2026-12-08"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")


def test_promote_moves_shadow_to_current_with_new_published_at(deps):
    seed_shadow(deps, "heart", "2026-12-08", published=1796500000000)
    put_rows(deps.trials, "heart", {"baseline-1#2026-12-08": "decided", "2026-12-04#2026-12-08": "open"})
    r = handler(ev("promote", "2026-12-08"), None, deps)
    cur = read_json(deps, "models/heart/current.json")
    assert cur["version"] == "2026-12-08" and cur["publishedAt"] == 1796600000000
    assert not exists(deps, "models/heart/shadow.json")
    assert len(r["trials"]) == 2
    assert r["publishedAt"] == NOW
    assert status(deps.trials, "heart", "baseline-1#2026-12-08") == "promoted"


def test_promote_wrong_version_refused_and_nothing_changes(deps):
    seed_shadow(deps, "heart", "2026-12-09")
    with pytest.raises(ValueError, match="nothing changed"):
        handler(ev("promote", "2026-12-08"), None, deps)
    assert exists(deps, "models/heart/shadow.json")
    assert not exists(deps, "models/heart/current.json")


def test_promote_without_shadow_refused(deps):
    with pytest.raises(ValueError, match="no shadow running for heart"):
        handler(ev("promote", "2026-12-08"), None, deps)


def test_retire_deletes_shadow_and_marks_retired(deps):
    seed_shadow(deps, "heart", "2026-12-08"); put_rows(deps.trials, "heart", {"baseline-1#2026-12-08": "open"})
    r = handler(ev("retire", "2026-12-08"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")
    assert status(deps.trials, "heart", "baseline-1#2026-12-08") == "retired"
    assert r["publishedAt"] is None


@pytest.mark.parametrize("e", [{"action": "nuke", "modality": "heart", "version": "v"},
                               {"action": "promote", "modality": "spleen", "version": "v"},
                               {"action": "promote", "modality": "heart"},
                               {"action": "promote", "modality": "heart", "version": ""},
                               {"action": "publish_shadow", "modality": "heart", "version": "../x"},
                               {"action": "publish_shadow", "modality": "heart", "version": "a/b"},
                               {"action": "publish_shadow", "modality": "heart", "version": "v#1"},
                               {"action": "publish_shadow", "modality": "heart", "version": "v 1"},
                               {"action": "publish_shadow", "modality": "heart", "version": "v'1"},
                               {"action": "promote", "modality": "heart", "version": "v" * 65},
                               {"action": "promote", "modality": 5, "version": "v1"}])
def test_bad_events_rejected(deps, e):
    if isinstance(e.get("version"), str) and e["version"] and e["modality"] == "heart":
        seed_publish(deps, "heart", e["version"])  # so only validation can refuse it
    with pytest.raises(ValueError, match="version must be|action|modality|required"):
        handler(e, None, deps)
    assert not exists(deps, "models/heart/shadow.json") and not exists(deps, "models/heart/current.json")
    assert deps.trials.scan()["Items"] == []


def test_publish_shadow_same_version_as_current_refused(deps):
    seed_current(deps, "heart"); seed_publish(deps, "heart", "2026-11-01")
    with pytest.raises(ValueError, match="identical to the current model"):
        handler(ev("publish_shadow", "2026-11-01"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")


def test_publish_shadow_same_sha_as_current_refused(deps):
    seed_current(deps, "heart"); seed_publish(deps, "heart", "2026-12-08")  # both use sha "ab"*32
    with pytest.raises(ValueError, match="identical to the current model"):
        handler(ev("publish_shadow", "2026-12-08"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")


def tombstone(deps, version, modality="heart"):
    return status(deps.trials, modality, f"~closed#{version}")


def test_promote_writes_tombstone_even_with_no_rows(deps):
    seed_shadow(deps, "heart", "2026-12-08")
    handler(ev("promote", "2026-12-08"), None, deps)
    assert tombstone(deps, "2026-12-08") == "promoted"


def test_retire_writes_tombstone_even_with_no_rows(deps):
    seed_shadow(deps, "heart", "2026-12-08")
    handler(ev("retire", "2026-12-08"), None, deps)
    assert tombstone(deps, "2026-12-08") == "retired"


def test_publish_shadow_tombstones_the_replaced_shadow_even_with_no_rows(deps):
    seed_shadow(deps, "heart", "2026-12-01"); seed_publish(deps, "heart", "2026-12-08")
    r = handler(ev("publish_shadow", "2026-12-08"), None, deps)
    assert tombstone(deps, "2026-12-01") == "superseded"
    assert tombstone(deps, "2026-12-08") is None
    assert r["trials"] == []


@pytest.mark.parametrize("final", ["promoted", "retired", "superseded"])
def test_publish_shadow_refuses_a_closed_version(deps, final):
    seed_publish(deps, "heart", "2026-12-08")
    deps.trials.put_item(Item={"modality": "heart", "pair": "~closed#2026-12-08", "status": final})
    with pytest.raises(ValueError, match=f"already {final}; publish it under a new version"):
        handler(ev("publish_shadow", "2026-12-08"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")


def test_publish_shadow_closed_version_of_other_modality_is_fine(deps):
    seed_publish(deps, "heart", "2026-12-08")
    deps.trials.put_item(Item={"modality": "skin", "pair": "~closed#2026-12-08", "status": "retired"})
    handler(ev("publish_shadow", "2026-12-08"), None, deps)
    assert read_json(deps, "models/heart/shadow.json")["version"] == "2026-12-08"


@pytest.mark.parametrize("v", ["2026-12-10-shadowtest", "local-test", "2026-12-10.2.3"])
def test_publish_shadow_refuses_versions_the_app_rejects(deps, v):
    seed_publish(deps, "heart", v)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        handler(ev("publish_shadow", v), None, deps)
    assert not exists(deps, "models/heart/shadow.json")


def test_publish_shadow_accepts_a_same_day_revision(deps):
    seed_publish(deps, "heart", "2026-12-10.2")
    handler(ev("publish_shadow", "2026-12-10.2"), None, deps)
    assert read_json(deps, "models/heart/shadow.json")["version"] == "2026-12-10.2"
