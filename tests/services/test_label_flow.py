import json
import uuid

import boto3
import pytest
from moto import mock_aws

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
        self.fail_notify = False
        settings = LabelSettings(outcomes_table=OUTCOMES, trials_table=TRIALS, rule=Rule(6, 10, 0.05),
                                 alert_topic_arn="arn:topic", model_admin_function="model-admin-fn")
        self.deps = api.Deps(s3=s3, bucket=BUCKET, ddb=ddb, settings=settings, notify=self._notify)

    def _notify(self, topic, subject, message):
        if self.fail_notify:
            raise RuntimeError("SNS publish failed")
        self.sent.append((topic, subject, message))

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


def test_six_shadow_wins_email_promote_once(env):
    for i in range(5):
        assert env.post(exam(), reviewerId="jd" if i % 2 else "ak")[1]["decision"] == "open"
    status, body = env.post(exam(), truthSource="confirmed")

    assert (status, body["decision"]) == (200, "promote")
    (topic, subject, message), = env.sent
    assert topic == "arn:topic"
    assert subject == "[AI for Life] ear shadow local-test: ready to promote"
    assert "only shadow right: 6" in message and "n: 6" in message and "p = 0.0312" in message
    assert '"action":"promote","modality":"ear","version":"local-test"' in message
    assert "--function-name model-admin-fn" in message
    assert "finished its trial against baseline-1" in message and "ear shadow model local-test" in message
    assert "  confirmed: 0 / 0 / 1 / 0" in message and "  review: 0 / 0 / 5 / 0" in message
    assert "  jd: 3 / 0 / 3" in message and "  ak: 3 / 0 / 3" in message
    assert env.trial()["status"] == "decided"


def test_ten_labels_no_win_email_retire(env):
    for i in range(10):
        truth = "AOM" if i < 5 else "COM"  # 5 shadow-right, 5 current-right
        body = env.post(exam(), truthLabel=truth)[1]
    assert body["decision"] == "retire"
    (_, subject, message), = env.sent
    assert subject == "[AI for Life] ear shadow local-test: should retire"
    assert "finished its trial against baseline-1" in message
    assert "n: 10" in message and "only current right: 5" in message and "only shadow right: 5" in message
    assert "p = 1.0000" in message
    assert "  confirmed: 0 / 0 / 0 / 0" in message and "  review: 0 / 5 / 5 / 0" in message
    assert "  jd: 10 / 5 / 5" in message
    assert '"action":"retire","modality":"ear","version":"local-test"' in message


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


def test_notify_failure_reopens_row(env):
    for _ in range(5):
        env.post(exam())
    env.fail_notify = True
    status, body = env.post(exam())

    assert (status, body) == (500, {"error": "internal error"})
    assert env.trial()["status"] == "open"

    env.fail_notify = False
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


def _admin(env, action, version, modality="ear"):
    from model_admin.handler import Deps as AdminDeps, handler as admin
    ptr = {"modality": modality, "version": version, "publishedAt": 1, "specVersion": "2.0", "sizeBytes": 1,
           "sha256": "cd" * 32, "bundle": "b.tar.bz2", "files": ["a.onnx"]}
    rec = {k: v for k, v in ptr.items() if k not in ("modality", "publishedAt")}
    put = lambda key, body: env.s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(body).encode())
    put(f"models/{modality}/{version}/publish.json", rec)
    if action != "publish_shadow":
        put(f"models/{modality}/shadow.json", ptr)
    admin({"action": action, "modality": modality, "version": version}, None,
          AdminDeps(s3=env.s3, bucket=BUCKET, trials=env.ddb.Table(TRIALS), now_ms=lambda: 5))


@pytest.mark.parametrize("action", ["promote", "retire"])
def test_late_label_after_close_with_no_rows_is_not_counted(env, action):
    _admin(env, action, "local-test")
    status, body = env.post(exam())

    assert (status, body["counted"]) == (200, False)
    assert env.trial() is None


def test_late_label_after_supersede_with_no_rows_is_not_counted(env):
    env.s3.put_object(Bucket=BUCKET, Key="models/ear/shadow.json", Body=json.dumps(
        {"modality": "ear", "version": "local-test", "publishedAt": 1, "specVersion": "2.0", "sizeBytes": 1,
         "sha256": "ef" * 32, "bundle": "b", "files": ["a"]}).encode())
    _admin(env, "publish_shadow", "2026-12-10")
    status, body = env.post(exam())

    assert (status, body["counted"]) == (200, False)
    assert env.trial() is None


def test_label_for_unclosed_shadow_still_counts_with_other_tombstones(env):
    _admin(env, "retire", "other-shadow")
    status, body = env.post(exam())

    assert (status, body["counted"]) == (200, True)


def test_same_pair_in_two_modalities_kept_apart(env):
    env.post(exam())
    env.post(exam(), modality="skin", truthLabel="MEL", current={"label": "NV"}, shadow={"label": "MEL"})

    assert env.trial()["only_shadow_right"] == 1
    assert env.trial(modality="skin")["only_shadow_right"] == 1


def test_invalid_label_is_400(env):
    assert env.post(exam(), truthLabel="aom")[0] == 400
