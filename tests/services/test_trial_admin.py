import boto3
import pytest
from moto import mock_aws

from shadow_trials import admin

TRIALS = "trials"


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("TRIALS_TABLE", TRIALS)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        t = ddb.create_table(
            TableName=TRIALS, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "modality", "KeyType": "HASH"}, {"AttributeName": "pair", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "modality", "AttributeType": "S"},
                                  {"AttributeName": "pair", "AttributeType": "S"}],
        )
        for modality, pair, status in [
            ("ear", "baseline-1#2", "open"),
            ("ear", "baseline-1#3", "decided"),
            ("ear", "baseline-1#4", "open"),
            ("ear", "baseline-0#1", "retired"),
            ("skin", "baseline-1#2", "open"),
        ]:
            t.put_item(Item={"modality": modality, "pair": pair, "status": status})
        yield t


def status(table, modality, pair):
    return table.get_item(Key={"modality": modality, "pair": pair})["Item"]["status"]


def call(action, modality="ear", pair="baseline-1#4"):
    return admin.handler({"action": action, "modality": modality, "pair": pair}, None)


def test_supersede_flips_other_open_or_decided_rows(table):
    result = call("supersede")

    assert sorted(result["superseded"]) == ["baseline-1#2", "baseline-1#3"]
    assert status(table, "ear", "baseline-1#4") == "open"
    assert status(table, "ear", "baseline-0#1") == "retired"
    assert status(table, "skin", "baseline-1#2") == "open"


def test_mark_promoted_on_decided(table):
    assert call("mark_promoted", pair="baseline-1#3") == {"ok": True, "status": "promoted"}
    assert status(table, "ear", "baseline-1#3") == "promoted"


def test_mark_retired_on_open_is_refused(table):
    assert call("mark_retired", pair="baseline-1#2") == {"ok": False, "status": "open"}
    assert status(table, "ear", "baseline-1#2") == "open"


def test_mark_on_missing_row_is_refused(table):
    assert call("mark_promoted", pair="nope#1") == {"ok": False, "status": None}


@pytest.mark.parametrize("event", [
    {"action": "delete_everything", "modality": "ear", "pair": "a#b"},
    {"action": "supersede", "modality": "eye", "pair": "a#b"},
    {"action": "supersede", "modality": "ear", "pair": "no-hash"},
])
def test_bad_events_raise(table, event):
    with pytest.raises(ValueError):
        admin.handler(event, None)
