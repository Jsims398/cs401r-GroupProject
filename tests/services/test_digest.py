import boto3
import pytest
from moto import mock_aws

from shadow_trials import digest
from shadow_trials.digest import Deps, handler
from shadow_trials.scoring import Rule
from tests.services.conftest import put_rows

TRIALS = "trials"


@pytest.fixture
def deps():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName=TRIALS, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "modality", "KeyType": "HASH"}, {"AttributeName": "pair", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "modality", "AttributeType": "S"},
                                  {"AttributeName": "pair", "AttributeType": "S"}],
        )
        sent = []
        d = Deps(trials=table, notify=lambda subject, body: sent.append((subject, body)),
                 topic_arn="arn:test", rule=Rule(6, 100, 0.05), admin_function="model-admin")
        d.sent = sent
        yield d


def test_digest_lists_running_trials_only(deps):
    put_rows(deps.trials, "heart", {"baseline-1#2026-12-08": "open", "baseline-1#old": "retired"},
             counts={"only_shadow_right": 7, "only_current_right": 3, "both_right": 13})
    r = handler({}, None, deps)
    assert r == {"sent": True, "trials": 1}
    subject, body = deps.sent[0]
    assert subject == "[AI for Life] shadow trials daily: 1 running"
    assert "heart" in body and "23/6" in body and "baseline-1#old" not in body


def test_digest_ignores_tombstone_rows(deps):
    put_rows(deps.trials, "heart", {"~closed#2026-12-01": "retired", "~closed#2026-12-02": "superseded"})
    assert handler({}, None, deps) == {"sent": False, "trials": 0} and deps.sent == []


def test_digest_counts_line_is_not_called_confirmed(deps):
    put_rows(deps.trials, "heart", {"baseline-1#s": "open"}, counts={"both_right": 1})
    handler({}, None, deps)
    body = deps.sent[0][1]
    assert "  counts: 1 / 0 / 0 / 0" in body and "confirmed:" not in body


def test_no_running_trials_sends_nothing(deps):
    assert handler({}, None, deps) == {"sent": False, "trials": 0} and deps.sent == []


def test_decided_row_mentions_decision_email_and_command(deps):
    put_rows(deps.trials, "ear", {"baseline-1#s2": "decided"}, counts={"only_shadow_right": 9})
    handler({}, None, deps)
    body = deps.sent[0][1]
    assert "decision email sent" in body
    assert "--function-name model-admin" in body and '"version":"s2"' in body


def test_default_deps_reads_env(monkeypatch):
    for k, v in {"TRIALS_TABLE": TRIALS, "ALERT_TOPIC_ARN": "arn:x", "MODEL_ADMIN_FUNCTION": "fn",
                 "N_MIN": "5", "N_MAX": "50", "P_MAX": "0.1"}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        d = digest.default_deps()
    assert d.rule == Rule(5, 50, 0.1) and d.admin_function == "fn" and d.topic_arn == "arn:x"
