import json
import uuid

import boto3
import pytest
from moto import mock_aws

from common.github import GitHubError
from ingest import handler as api
from ingest.labels import LabelSettings
from shadow_trials import store
from shadow_trials.scoring import Rule

BUCKET = "data-bucket"
OUTCOMES, TRIALS = "outcomes", "trials"
PAIR = "baseline-1#local-test"


def create_tables(ddb):
    ddb.create_table(
        TableName=OUTCOMES, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "examId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "examId", "AttributeType": "S"},
                              {"AttributeName": "trial", "AttributeType": "S"}],
        GlobalSecondaryIndexes=[{"IndexName": "trial-index",
                                 "KeySchema": [{"AttributeName": "trial", "KeyType": "HASH"}],
                                 "Projection": {"ProjectionType": "ALL"}}],
    )
    ddb.create_table(
        TableName=TRIALS, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "modality", "KeyType": "HASH"}, {"AttributeName": "pair", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "modality", "AttributeType": "S"},
                              {"AttributeName": "pair", "AttributeType": "S"}],
    )


class Env:
    def __init__(self, s3, ddb):
        self.s3, self.ddb, self.sent = s3, ddb, []
        self.fail_dispatch = False
        settings = LabelSettings(outcomes_table=OUTCOMES, trials_table=TRIALS, rule=Rule(6, 10, 0.05),
                                 github_repo="owner/app", token_secret_arn="arn:secret", github_api_url="http://stub")
        self.deps = api.Deps(s3=s3, bucket=BUCKET, ddb=ddb, settings=settings,
                             dispatch=self._dispatch, get_token=lambda arn: "test-token")

    def _dispatch(self, repo, event_type, payload, token, api_url):
        if self.fail_dispatch:
            raise GitHubError("GitHub dispatch failed: HTTP 502")
        self.sent.append((event_type, payload))

    def post(self, exam_id, **changes):
        body = {
            "modality": "ear", "truthLabel": "AOM", "truthSource": "review", "reviewerId": "jd",
            "labeledAtMs": 1796047509000, "modelVersion": "baseline-1",
            "current": {"label": "COM"}, "shadowModelVersion": "local-test", "shadow": {"label": "AOM"},
        }
        for k, v in changes.items():
            if v is None:
                body.pop(k, None)
            else:
                body[k] = v
        event = {"resource": "/exams/{examId}/label", "httpMethod": "POST",
                 "pathParameters": {"examId": exam_id}, "body": json.dumps(body)}
        r = api.handler(event, None, deps=self.deps)
        return r["statusCode"], json.loads(r["body"])

    def trial(self, pair=PAIR, modality="ear"):
        return self.ddb.Table(TRIALS).get_item(Key={"modality": modality, "pair": pair}, ConsistentRead=True).get("Item")


@pytest.fixture
def env():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        create_tables(ddb)
        yield Env(s3, ddb)


def exam():
    return str(uuid.uuid4())


def test_label_without_shadow_stored_not_counted(env):
    e = exam()
    status, body = env.post(e, shadow=None, shadowModelVersion=None)

    assert (status, body) == (200, {"examId": e, "counted": False, "decision": "open"})
    stored = json.loads(env.s3.get_object(Bucket=BUCKET, Key=f"app-uploads/labeled/ear/{e}/label.json")["Body"].read())
    assert stored["truthLabel"] == "AOM" and stored["examId"] == e
    assert env.trial() is None


def test_label_with_shadow_counts_outcome(env):
    status, body = env.post(exam())

    assert (status, body["counted"], body["decision"]) == (200, True, "open")
    row = env.trial()
    assert row["status"] == "open" and row["only_shadow_right"] == 1


def test_repeat_identical_label_counts_once(env):
    e = exam()
    env.post(e)
    status, body = env.post(e)

    assert status == 200 and body["counted"] is False
    assert env.trial()["only_shadow_right"] == 1


def test_review_then_confirmed_moves_count(env):
    e = exam()
    env.post(e, truthLabel="AOM")
    status, _ = env.post(e, truthLabel="COM", truthSource="confirmed")

    assert status == 200
    row = env.trial()
    assert row["only_current_right"] == 1 and row["only_shadow_right"] == 0


def test_review_then_confirmed_same_outcome_keeps_count(env):
    e = exam()
    env.post(e)
    status, _ = env.post(e, truthSource="confirmed")

    assert status == 200 and env.trial()["only_shadow_right"] == 1


def test_confirmed_then_review_is_409(env):
    e = exam()
    env.post(e, truthSource="confirmed")
    assert env.post(e, truthSource="review", truthLabel="COM")[0] == 409


def test_confirmed_then_different_confirmed_is_409(env):
    e = exam()
    env.post(e, truthSource="confirmed")
    assert env.post(e, truthSource="confirmed", truthLabel="COM")[0] == 409


def test_review_then_different_review_is_409(env):
    e = exam()
    env.post(e)
    assert env.post(e, truthLabel="COM")[0] == 409


def test_six_shadow_wins_dispatch_model_promote_once(env):
    for i in range(5):
        assert env.post(exam(), reviewerId="jd" if i % 2 else "ak")[1]["decision"] == "open"
    status, body = env.post(exam(), truthSource="confirmed")

    assert (status, body["decision"]) == (200, "promote")
    (event_type, payload), = env.sent
    assert event_type == "model-promote"
    assert payload["modality"] == "ear"
    assert (payload["current_version"], payload["shadow_version"]) == ("baseline-1", "local-test")
    assert (payload["n"], payload["only_shadow_right"], payload["p_value"]) == (6, 6, 0.03125)
    assert payload["by_source"]["confirmed"]["only_shadow_right"] == 1
    assert payload["by_source"]["review"]["only_shadow_right"] == 5
    assert payload["by_reviewer"]["jd"]["n"] + payload["by_reviewer"]["ak"]["n"] == 6
    assert env.trial()["status"] == "decided"


def test_ten_labels_no_win_dispatch_model_retire(env):
    for i in range(10):
        truth = "AOM" if i < 5 else "COM"  # 5 shadow-right, 5 current-right
        body = env.post(exam(), truthLabel=truth)[1]
    assert body["decision"] == "retire"
    assert [t for t, _ in env.sent] == ["model-retire"]


def test_decided_row_stores_but_not_counted(env):
    for _ in range(6):
        env.post(exam())
    e = exam()
    status, body = env.post(e)

    assert (status, body["counted"]) == (200, False)
    assert env.s3.head_object(Bucket=BUCKET, Key=f"app-uploads/labeled/ear/{e}/label.json")
    assert env.trial()["only_shadow_right"] == 6
    assert len(env.sent) == 1


def test_decision_fires_once_under_race(env):
    for _ in range(5):
        env.post(exam())
    # sixth outcome counted without deciding, then two deciders race
    env.ddb.Table(TRIALS).update_item(Key={"modality": "ear", "pair": PAIR},
                                      UpdateExpression="ADD only_shadow_right :one",
                                      ExpressionAttributeValues={":one": 1})
    first = store.try_decide(env.ddb, TRIALS, OUTCOMES, "ear", PAIR, Rule(6, 10, 0.05))
    second = store.try_decide(env.ddb, TRIALS, OUTCOMES, "ear", PAIR, Rule(6, 10, 0.05))

    assert [first is not None, second is not None] == [True, False]


def test_dispatch_failure_reopens_row(env):
    for _ in range(5):
        env.post(exam())
    env.fail_dispatch = True
    status, body = env.post(exam())

    assert (status, body) == (500, {"error": "internal error"})
    assert env.trial()["status"] == "open"

    env.fail_dispatch = False
    status, body = env.post(exam())
    assert (status, body["decision"]) == (200, "promote")
    assert len(env.sent) == 1


def test_superseded_row_not_counted(env):
    env.post(exam())
    env.ddb.Table(TRIALS).update_item(Key={"modality": "ear", "pair": PAIR},
                                      UpdateExpression="SET #s = :s",
                                      ExpressionAttributeNames={"#s": "status"},
                                      ExpressionAttributeValues={":s": "superseded"})
    status, body = env.post(exam())

    assert (status, body["counted"]) == (200, False)
    assert env.trial()["only_shadow_right"] == 1


def test_same_pair_in_two_modalities_kept_apart(env):
    env.post(exam())
    env.post(exam(), modality="skin", truthLabel="MEL", current={"label": "NV"}, shadow={"label": "MEL"})

    assert env.trial()["only_shadow_right"] == 1
    assert env.trial(modality="skin")["only_shadow_right"] == 1


def test_invalid_label_is_400(env):
    assert env.post(exam(), truthLabel="aom")[0] == 400
