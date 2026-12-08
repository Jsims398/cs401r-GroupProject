"""Model distribution manifest route (moto S3, no AWS calls)."""
import json

import boto3
import pytest
from moto import mock_aws

from model_dist.handler import Deps, handler

BUCKET = "artifacts-test"
MODALITY = "heart"
VERSION = "2026-12-04"


def pointer(**overrides) -> dict:
    value = {
        "modality": MODALITY,
        "version": VERSION,
        "publishedAt": 1796342700000,
        "specVersion": "1.2",
        "sizeBytes": 1893376,
        "sha256": "9f2c" * 16,
        "bundle": f"{MODALITY}-{VERSION}.tar.bz2",
        "files": ["heart_sound_cnn.onnx", "heart_sound_cnn_spec.json"],
    }
    value.update(overrides)
    return value


@pytest.fixture
def deps():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-2")
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": "us-east-2"},
        )
        yield Deps(s3=s3, bucket=BUCKET, presign_expiry_s=900)


def publish(deps, value: dict, modality: str = MODALITY, slot: str = "current") -> None:
    deps.s3.put_object(
        Bucket=BUCKET,
        Key=f"models/{modality}/{slot}.json",
        Body=json.dumps(value).encode(),
    )


def event(modality: str = MODALITY, route="/models/{modality}/latest", method="POST", body=None) -> dict:
    return {
        "resource": route,
        "httpMethod": method,
        "pathParameters": {"modality": modality},
        "body": body,
    }


def body(response: dict) -> dict:
    return json.loads(response["body"])


def test_returns_current_manifest_with_presigned_url(deps):
    publish(deps, pointer())
    response = handler(event(), None, deps)
    assert response["statusCode"] == 200
    result = body(response)
    assert result["modality"] == MODALITY
    assert result["version"] == VERSION
    assert result["publishedAt"] == 1796342700000
    assert result["specVersion"] == "1.2"
    assert result["sizeBytes"] == 1893376
    assert result["files"] == ["heart_sound_cnn.onnx", "heart_sound_cnn_spec.json"]


def test_presigned_url_points_at_the_versioned_bundle(deps):
    publish(deps, pointer())
    url = body(handler(event(), None, deps))["url"]
    assert f"models/{MODALITY}/{VERSION}/{MODALITY}-{VERSION}.tar.bz2" in url
    assert "X-Amz-Signature" in url
    assert "X-Amz-Expires=900" in url


def test_expires_at_tracks_the_presign_window(deps):
    publish(deps, pointer())
    result = body(handler(event(), None, deps))
    # expiresAt is now + 900s, so it must be comfortably in the future
    assert result["expiresAt"] > 1_700_000_000_000


def test_no_pointer_is_404_not_an_error(deps):
    response = handler(event(), None, deps)
    assert response["statusCode"] == 404
    assert "no current model published" in body(response)["error"]


def test_unknown_modality_is_400(deps):
    response = handler(event("spleen"), None, deps)
    assert response["statusCode"] == 400
    assert "modality must be one of" in body(response)["error"]


def test_each_modality_is_served_independently(deps):
    publish(deps, pointer(), modality="lung")
    assert handler(event("heart"), None, deps)["statusCode"] == 404
    assert handler(event("lung"), None, deps)["statusCode"] == 200


def test_malformed_pointer_never_leaks_internals(deps):
    deps.s3.put_object(Bucket=BUCKET, Key=f"models/{MODALITY}/current.json", Body=b"not json")
    response = handler(event(), None, deps)
    assert response["statusCode"] == 500
    assert body(response)["error"] == "internal error"


def test_pointer_missing_fields_is_500(deps):
    publish(deps, {"version": VERSION})
    assert handler(event(), None, deps)["statusCode"] == 500


def test_bundle_with_path_segments_is_rejected(deps):
    publish(deps, pointer(bundle="../../etc/passwd"))
    assert handler(event(), None, deps)["statusCode"] == 500


def test_empty_files_list_is_rejected(deps):
    publish(deps, pointer(files=[]))
    assert handler(event(), None, deps)["statusCode"] == 500


def test_non_post_is_405(deps):
    assert handler(event(method="GET"), None, deps)["statusCode"] == 405


def test_empty_body_serves_current_with_slot(deps):
    publish(deps, pointer())
    for b in (None, "", "{}", '{"slot":"current"}'):
        r = body(handler(event(body=b), None, deps))
        assert r["slot"] == "current" and r["version"] == VERSION


def test_shadow_slot_reads_shadow_pointer(deps):
    publish(deps, pointer())
    publish(deps, pointer(version="2026-12-08", publishedAt=1796500000000), slot="shadow")
    r = body(handler(event(body='{"slot":"shadow"}'), None, deps))
    assert r["slot"] == "shadow" and r["version"] == "2026-12-08"
    assert "models/heart/2026-12-08/" in r["url"]


def test_no_shadow_running_is_404(deps):
    publish(deps, pointer())
    r = handler(event(body='{"slot":"shadow"}'), None, deps)
    assert r["statusCode"] == 404 and "no shadow model" in body(r)["error"]


@pytest.mark.parametrize("b", ['{"slot":"canary"}', "[1]", "not json", '{"slot":5}'])
def test_bad_body_is_400(deps, b):
    publish(deps, pointer())
    assert handler(event(body=b), None, deps)["statusCode"] == 400
