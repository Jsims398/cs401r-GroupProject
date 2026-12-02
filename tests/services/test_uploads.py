import base64
import json

import boto3
import pytest
from moto import mock_aws

from ingest import handler as api
from ingest.uploads import complete_upload, create_upload
from ingest.validation import validate_upload_request
from ingest.errors import NotFound

BUCKET = "data-bucket"
EXAM = "3f2a9c1e-7b4d-4e8a-9c2f-1a2b3c4d5e6f"
BODY = {
    "examId": EXAM,
    "metadata": {"modality": "heart", "label": "normal", "sex": "F"},
    "files": [{"name": "heart_1_raw.wav", "contentType": "audio/wav", "sizeBytes": 10}],
}


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def keys(s3):
    return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", []))


def test_create_returns_one_target_per_file_with_contract_key_and_size_limit(s3):
    result = create_upload(validate_upload_request(BODY), s3, BUCKET)

    assert result["examId"] == EXAM
    (target,) = result["uploads"]
    assert target["name"] == "heart_1_raw.wav"
    assert target["fields"]["key"] == f"app-uploads/raw/heart/{EXAM}/heart_1_raw.wav"
    policy = json.loads(base64.b64decode(target["fields"]["policy"]))
    assert ["content-length-range", 1, 26214400] in policy["conditions"]


def test_create_writes_metadata_json(s3):
    create_upload(validate_upload_request(BODY), s3, BUCKET)

    meta = json.loads(s3.get_object(Bucket=BUCKET, Key=f"app-uploads/raw/heart/{EXAM}/metadata.json")["Body"].read())
    assert meta["examId"] == EXAM
    assert meta["label"] == "normal"


def test_repeat_create_is_idempotent(s3):
    first = create_upload(validate_upload_request(BODY), s3, BUCKET)
    second = create_upload(validate_upload_request(BODY), s3, BUCKET)

    assert [u["fields"]["key"] for u in first["uploads"]] == [u["fields"]["key"] for u in second["uploads"]]


def test_no_files_returns_empty_uploads(s3):
    assert create_upload(validate_upload_request({**BODY, "files": []}), s3, BUCKET)["uploads"] == []


def test_complete_after_create_writes_marker(s3):
    create_upload(validate_upload_request(BODY), s3, BUCKET)

    assert complete_upload(EXAM, s3, BUCKET) == {"examId": EXAM, "status": "complete"}
    assert f"app-uploads/raw/heart/{EXAM}/_complete" in keys(s3)


def test_complete_unknown_exam_is_not_found(s3):
    with pytest.raises(NotFound):
        complete_upload(EXAM, s3, BUCKET)


# ── handler routing ──────────────────────────────────────────────────────────

def event(resource, body, exam_id=None):
    return {
        "resource": resource,
        "httpMethod": "POST",
        "pathParameters": {"examId": exam_id} if exam_id else None,
        "body": body if isinstance(body, str) or body is None else json.dumps(body),
    }


def call(e, s3):
    deps = api.Deps(s3=s3, bucket=BUCKET)
    response = api.handler(e, None, deps=deps)
    return response["statusCode"], json.loads(response["body"])


def test_handler_create_and_complete(s3):
    status, body = call(event("/uploads", BODY), s3)
    assert status == 200 and body["uploads"][0]["name"] == "heart_1_raw.wav"

    status, body = call(event("/uploads/{examId}/complete", {}, EXAM), s3)
    assert (status, body) == (200, {"examId": EXAM, "status": "complete"})


def test_handler_bad_json_is_400(s3):
    status, body = call(event("/uploads", "{not json"), s3)
    assert status == 400 and "JSON" in body["error"]


def test_handler_validation_error_is_400(s3):
    status, _ = call(event("/uploads", {**BODY, "examId": "x"}), s3)
    assert status == 400


def test_handler_too_large_is_413(s3):
    files = [{"name": "a.wav", "contentType": "audio/wav", "sizeBytes": 26_214_401}]
    status, _ = call(event("/uploads", {**BODY, "files": files}), s3)
    assert status == 413


def test_handler_unknown_exam_complete_is_404(s3):
    status, _ = call(event("/uploads/{examId}/complete", {}, EXAM), s3)
    assert status == 404


def test_handler_unknown_route_is_404(s3):
    status, _ = call(event("/nope", {}), s3)
    assert status == 404


def test_handler_internal_error_is_500_without_details(s3, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(api, "create_upload", boom)
    status, body = call(event("/uploads", BODY), s3)
    assert (status, body) == (500, {"error": "internal error"})


def test_handler_complete_rejects_bad_exam_id(s3):
    status, body = call(event("/uploads/{examId}/complete", {}, "..%2F..%2Fx"), s3)
    assert status == 400 and "examId" in body["error"]
