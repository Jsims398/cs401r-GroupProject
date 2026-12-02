import copy
import json
import logging
from pathlib import Path

import pytest

from common.github import GitHubError
from model_release import dispatch

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "model_package_state_change.json").read_text())
ARN = "arn:aws:sagemaker:us-east-1:000000000000:model-package/ai-for-life-local-lung/7"


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setenv("GITHUB_REPO", "owner/app")
    monkeypatch.setenv("GITHUB_TOKEN_SECRET_ARN", "arn:secret")
    monkeypatch.setenv("MODEL_GROUPS", "ai-for-life-local-heart,ai-for-life-local-lung")
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    monkeypatch.setattr(dispatch, "get_secret_string", lambda arn: "test-token")
    monkeypatch.setattr(dispatch, "send_dispatch", lambda *a, **kw: calls.append((a, kw)))
    return calls


def event(**detail_changes):
    e = copy.deepcopy(FIXTURE)
    for key, value in detail_changes.items():
        if value is None:
            e["detail"]["CustomerMetadataProperties"].pop(key, None)
        elif key in e["detail"]:
            e["detail"][key] = value
        else:
            e["detail"]["CustomerMetadataProperties"][key] = value
    return e


def test_pending_package_dispatches_model_shadow(sent):
    result = dispatch.handler(event(), None)

    assert result == {"dispatched": True, "reason": "model-shadow sent"}
    (args, kwargs), = sent
    repo, event_type, payload, token = args
    assert (repo, event_type, token) == ("owner/app", "model-shadow", "test-token")
    assert payload == {
        "modality": "lung",
        "version": "7",
        "package_arn": ARN,
        "artifacts_uri": "s3://ai-for-life-local-artifacts/models/lung/7/",
        "metrics": {"accuracy": 0.91},
    }
    assert kwargs["api_url"] == "https://api.github.com"


def test_custom_api_url_from_env(sent, monkeypatch):
    monkeypatch.setenv("GITHUB_API_URL", "http://host.docker.internal:8765")
    dispatch.handler(event(), None)
    assert sent[0][1]["api_url"] == "http://host.docker.internal:8765"


def test_approved_status_skipped(sent):
    result = dispatch.handler(event(ModelApprovalStatus="Approved"), None)
    assert result == {"dispatched": False, "reason": "status Approved"}
    assert sent == []


def test_unknown_group_skipped(sent):
    result = dispatch.handler(event(ModelPackageGroupName="someone-else"), None)
    assert result == {"dispatched": False, "reason": "group someone-else not managed"}
    assert sent == []


def test_bad_metrics_json_dispatches_empty_metrics_and_warns(sent, caplog):
    with caplog.at_level(logging.WARNING):
        dispatch.handler(event(metrics="{not json"), None)
    assert sent[0][0][2]["metrics"] == {}
    assert "metrics" in caplog.text


def test_missing_metrics_dispatches_empty_metrics(sent):
    dispatch.handler(event(metrics=None), None)
    assert sent[0][0][2]["metrics"] == {}


def test_missing_modality_raises(sent):
    with pytest.raises(ValueError, match="modality"):
        dispatch.handler(event(modality=None), None)
    assert sent == []


def test_artifacts_uri_wrong_modality_raises(sent):
    with pytest.raises(ValueError, match="artifacts_uri"):
        dispatch.handler(event(artifacts_uri="s3://b/models/heart/7/"), None)


def test_github_error_propagates(sent, monkeypatch):
    def fail(*a, **kw):
        raise GitHubError("GitHub dispatch failed: HTTP 502")

    monkeypatch.setattr(dispatch, "send_dispatch", fail)
    with pytest.raises(GitHubError):
        dispatch.handler(event(), None)


def test_log_line_has_no_token_or_metrics(sent, caplog):
    with caplog.at_level(logging.INFO):
        dispatch.handler(event(), None)
    assert "test-token" not in caplog.text
    assert "0.91" not in caplog.text
    assert '"action": "dispatch"' in caplog.text


def test_package_not_completed_skipped(sent):
    result = dispatch.handler(event(ModelPackageStatus="InProgress"), None)
    assert result == {"dispatched": False, "reason": "package InProgress"}
    assert sent == []


def test_package_with_stage_already_set_skipped(sent):
    result = dispatch.handler(event(stage="shadow"), None)
    assert result == {"dispatched": False, "reason": "already staged as shadow"}
    assert sent == []
