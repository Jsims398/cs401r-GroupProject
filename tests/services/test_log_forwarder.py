import base64
import gzip
import json

import boto3
import pytest
from moto import mock_aws

from common import secrets
from log_forwarder import handler as fwd


def sub_event(log_group, stream, messages, message_type="DATA_MESSAGE"):
    payload = {"messageType": message_type, "logGroup": log_group, "logStream": stream,
               "logEvents": [{"id": str(i), "timestamp": 1796422020000 + i, "message": m}
                             for i, m in enumerate(messages)]}
    return {"awslogs": {"data": base64.b64encode(gzip.compress(json.dumps(payload).encode())).decode()}}


class FakeResp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Opener:
    def __init__(self, status=204):
        self.status, self.requests = status, []

    def __call__(self, req, timeout):
        self.requests.append(req)
        return FakeResp(self.status)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("LOKI_URL", "https://loki.example/")
    monkeypatch.setenv("NAME_PREFIX", "ai-for-life-dev")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.delenv("LOKI_AUTH_SECRET_ARN", raising=False)
    secrets.clear_cache()


def test_lambda_lines_get_service_level_and_kind():
    opener = Opener()
    ev = sub_event("/aws/lambda/ai-for-life-dev-ingest", "2026/12/10/[$LATEST]abc", [
        "START RequestId: 1 Version: $LATEST",
        "[INFO]\t2026-12-10T00:00:00Z\t1\t{\"action\": \"label\"}",
        "[ERROR]\t2026-12-10T00:00:00Z\t1\tboom",
        "REPORT RequestId: 1\tDuration: 12.5 ms\tBilled Duration: 13 ms\tMemory Size: 256 MB\tMax Memory Used: 80 MB",
    ])
    out = fwd.handler(ev, None, opener=opener)
    assert out == {"pushed": 4, "status": 204}
    req = opener.requests[0]
    assert req.full_url == "https://loki.example/loki/api/v1/push"
    streams = {(s["stream"]["level"], s["stream"]["kind"]): s for s in json.loads(req.data)["streams"]}
    assert set(streams) == {("info", "platform"), ("info", "app"), ("error", "app")}
    labels = streams[("error", "app")]["stream"]
    assert labels["service"] == "ingest" and labels["source"] == "lambda" and labels["env"] == "dev"
    assert len(streams[("info", "platform")]["values"]) == 2
    ts = [int(v[0]) for v in streams[("info", "platform")]["values"]]
    assert ts == sorted(ts) and ts[0] == 1796422020000 * 1_000_000


@pytest.mark.parametrize("group,stream,service,source", [
    ("/aws/sagemaker/TrainingJobs", "lung-train-123/algo-1-1700000000", "sagemaker-trainingjobs", "sagemaker"),
    ("/aws/sagemaker/ProcessingJobs", "prep-9/algo-1", "sagemaker-processingjobs", "sagemaker"),
    ("/aws/apigateway/ai-for-life-dev-access", "x", "api-gateway", "apigateway"),
    ("/aws-glue/jobs/error", "jr_1", "glue-error", "glue"),
    ("/aws/events/ai-for-life-dev-sagemaker", "x", "sagemaker", "eventbridge"),
])
def test_labels_for_other_sources(group, stream, service, source):
    labels = fwd.labels_for(group, stream, "ai-for-life-dev", "dev")
    assert labels["service"] == service and labels["source"] == source
    if source == "sagemaker":
        assert labels["job"] == stream.split("/")[0]


def test_json_line_level():
    assert fwd.level_and_kind('{"level": "WARNING", "msg": "x"}') == ("warning", "app")
    assert fwd.level_and_kind("Traceback (most recent call last):") == ("error", "app")


def test_control_message_is_skipped():
    opener = Opener()
    assert fwd.handler(sub_event("/aws/lambda/x", "s", ["CWL CONTROL MESSAGE"], "CONTROL_MESSAGE"), None, opener) == {"pushed": 0}
    assert opener.requests == []


def test_missing_url_drops_without_error(monkeypatch):
    monkeypatch.setenv("LOKI_URL", "")
    opener = Opener()
    assert fwd.handler(sub_event("/aws/lambda/x", "s", ["hi"]), None, opener) == {"pushed": 0}
    assert opener.requests == []


def test_non_2xx_raises_so_lambda_retries():
    with pytest.raises(RuntimeError):
        fwd.handler(sub_event("/aws/lambda/x", "s", ["hi"]), None, opener=Opener(status=500))


@mock_aws
def test_basic_auth_and_tenant_from_secret(monkeypatch):
    sm = boto3.client("secretsmanager")
    arn = sm.create_secret(Name="loki", SecretString=json.dumps(
        {"username": "123", "password": "tok", "tenant": "team"}))["ARN"]
    monkeypatch.setenv("LOKI_AUTH_SECRET_ARN", arn)
    opener = Opener()
    fwd.handler(sub_event("/aws/lambda/x", "s", ["hi"]), None, opener=opener)
    h = {k.lower(): v for k, v in opener.requests[0].header_items()}
    assert h["authorization"] == "Basic " + base64.b64encode(b"123:tok").decode()
    assert h["x-scope-orgid"] == "team"


@mock_aws
def test_bearer_token_from_secret(monkeypatch):
    sm = boto3.client("secretsmanager")
    arn = sm.create_secret(Name="loki2", SecretString=json.dumps({"token": "abc"}))["ARN"]
    monkeypatch.setenv("LOKI_AUTH_SECRET_ARN", arn)
    opener = Opener()
    fwd.handler(sub_event("/aws/lambda/x", "s", ["hi"]), None, opener=opener)
    assert dict(opener.requests[0].header_items())["Authorization"] == "Bearer abc"


def test_full_push_url_is_not_doubled():
    opener = Opener()
    fwd.push("https://logs-prod-042.grafana.net/loki/api/v1/push/", {"streams": []}, {}, opener=opener)
    assert opener.requests[0].full_url == "https://logs-prod-042.grafana.net/loki/api/v1/push"
