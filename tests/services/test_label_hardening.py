"""Review fixes: transient conflicts, stuck decisions, relabel identity (final review #2-#4)."""
import uuid

import pytest
from botocore.exceptions import ClientError

from shadow_trials import store
from shadow_trials.scoring import Rule
from tests.services.test_label_flow import OUTCOMES, PAIR, TRIALS, env  # noqa: F401  (fixture)

RULE = Rule(6, 10, 0.05)


def exam():
    return str(uuid.uuid4())


def cancelled(client, *codes):
    return client.exceptions.TransactionCanceledException(
        {"Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
         "CancellationReasons": [{"Code": c} for c in codes]},
        "TransactWriteItems",
    )


# ── #2 transient conflicts are retryable, never 409 ─────────────────────────

def test_transaction_conflict_is_503_not_409(env, monkeypatch):
    client = env.ddb.meta.client

    def conflict(**kw):
        raise cancelled(client, "None", "TransactionConflict")

    monkeypatch.setattr(client, "transact_write_items", conflict)
    status, body = env.post(exam())

    assert status == 503 and "retry" in body["error"]


def test_racing_identical_retry_is_duplicate_not_409(env, monkeypatch):
    e = exam()
    client = env.ddb.meta.client
    real = client.transact_write_items

    def other_request_wins(**kw):
        real(**kw)  # the identical concurrent request lands first...
        raise cancelled(client, "ConditionalCheckFailed", "None")  # ...so ours fails its condition

    monkeypatch.setattr(client, "transact_write_items", other_request_wins)
    status, body = env.post(e)

    assert status == 200 and body["counted"] is False


# ── #3 a decision is never stranded ─────────────────────────────────────────

def decided_row(env, decided_at, dispatched=False):
    for _ in range(6):
        env.ddb.Table(TRIALS).update_item(Key={"modality": "ear", "pair": PAIR},
                                          UpdateExpression="ADD only_shadow_right :one",
                                          ExpressionAttributeValues={":one": 1})
    expr = "SET #s = :d, decision = :p, decidedAt = :t" + (", dispatchedAt = :t" if dispatched else "")
    env.ddb.Table(TRIALS).update_item(Key={"modality": "ear", "pair": PAIR}, UpdateExpression=expr,
                                      ExpressionAttributeNames={"#s": "status"},
                                      ExpressionAttributeValues={":d": "decided", ":p": "promote", ":t": decided_at})


def test_stale_undispatched_decision_is_resent(env):
    decided_row(env, decided_at=1_000)

    again = store.try_decide(env.ddb, TRIALS, OUTCOMES, "ear", PAIR, RULE, now_s=1_000 + store.STALE_DECISION_S + 1)

    assert again is not None and again["event_type"] == "model-promote"


def test_fresh_undispatched_decision_is_not_resent(env):
    decided_row(env, decided_at=1_000)

    assert store.try_decide(env.ddb, TRIALS, OUTCOMES, "ear", PAIR, RULE, now_s=1_010) is None


def test_dispatched_decision_is_never_resent(env):
    decided_row(env, decided_at=1_000, dispatched=True)

    assert store.try_decide(env.ddb, TRIALS, OUTCOMES, "ear", PAIR, RULE, now_s=10_000_000) is None


def test_successful_dispatch_marks_row(env):
    for _ in range(6):
        env.post(exam())

    assert "dispatchedAt" in env.trial()


# ── #4 relabels and duplicates must match the stored exam ───────────────────

def test_relabel_with_different_pair_is_409(env):
    e = exam()
    env.post(e)
    status, _ = env.post(e, truthSource="confirmed", shadowModelVersion="other")

    assert status == 409
    assert env.trial()["only_shadow_right"] == 1
    assert env.trial(pair="baseline-1#other") is None


def test_relabel_dropping_shadow_is_409(env):
    e = exam()
    env.post(e)
    assert env.post(e, truthSource="confirmed", shadow=None, shadowModelVersion=None)[0] == 409


def test_duplicate_with_different_modality_is_409(env):
    e = exam()
    no_shadow = dict(shadow=None, shadowModelVersion=None, truthLabel="normal", current={"label": "normal"})
    env.post(e, modality="heart", **no_shadow)
    status, _ = env.post(e, modality="lung", **no_shadow)  # same label/source/reviewer, other modality

    assert status == 409
    with pytest.raises(ClientError):
        env.s3.head_object(Bucket="data-bucket", Key=f"app-uploads/labeled/lung/{e}/label.json")
