"""Trial admin Lambda, invoked by the app repo workflows (P5) after a PR merges or closes.

Event: {"action": "supersede" | "mark_promoted" | "mark_retired", "modality": str, "pair": str}
  supersede      a new shadow for `modality` was merged: every other open/decided row stops counting
  mark_promoted  the promote PR merged:  decided -> promoted
  mark_retired   the retire PR merged (or promote PR closed): decided -> retired
"""
import json
import logging
import os

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from shadow_trials.labels import MODALITIES
from shadow_trials.store import closed_key

log = logging.getLogger()
log.setLevel(logging.INFO)

_FINAL = {"mark_promoted": "promoted", "mark_retired": "retired"}
_SUPERSEDABLE = ("open", "decided")
_CLOSING = ("promoted", "retired")


def handler(event: dict, context, ddb=None) -> dict:
    action, modality, pair = event.get("action"), event.get("modality"), event.get("pair")
    if action not in ("supersede", *_FINAL):
        raise ValueError(f"unknown action {action!r}")
    if modality not in MODALITIES:
        raise ValueError(f"unknown modality {modality!r}")
    if not isinstance(pair, str) or pair.count("#") != 1:
        raise ValueError("pair must look like <current>#<shadow>")
    table = (ddb or boto3.resource("dynamodb")).Table(os.environ["TRIALS_TABLE"])

    result = _supersede(table, modality, pair) if action == "supersede" else _finish(table, modality, pair, _FINAL[action])
    log.info(json.dumps({"action": action, "modality": modality, "pair": pair, "result": result}))
    return result


def _supersede(table, modality: str, keep_pair: str) -> dict:
    superseded = [
        row["pair"] for row in _rows(table, modality)
        if row["pair"] != keep_pair and _close_row(table, modality, row, "superseded")
    ]
    return {"superseded": superseded}


def close_shadow_trials(table, modality: str, shadow_version: str, final: str) -> list[str]:
    """Move every open/decided row of `modality` for this shadow version to `final`; return changed pairs."""
    if final not in _CLOSING:
        raise ValueError(f"final must be one of {_CLOSING}, got {final!r}")
    tombstone_shadow(table, modality, shadow_version, final)
    return [
        row["pair"] for row in _rows(table, modality)
        if _shadow_of(row["pair"]) == shadow_version and _close_row(table, modality, row, final)
    ]


def supersede_other_shadows(table, modality: str, keep_shadow_version: str) -> list[str]:
    """Supersede open/decided rows of `modality` whose shadow is not `keep_shadow_version`; return changed pairs."""
    closed = [
        row for row in _rows(table, modality)
        if _shadow_of(row["pair"]) != keep_shadow_version and _close_row(table, modality, row, "superseded")
    ]
    for shadow in {_shadow_of(row["pair"]) for row in closed}:
        tombstone_shadow(table, modality, shadow, "superseded")
    return [row["pair"] for row in closed]


def tombstone_shadow(table, modality: str, shadow_version: str, final: str) -> None:
    """Record that this shadow version is closed, so a late label cannot open a trial row for it.

    The row has a closed status, so the digest and the close/supersede scans ignore it.
    """
    table.put_item(Item={"modality": modality, "pair": closed_key(shadow_version), "status": final})


def _shadow_of(pair: str) -> str:
    return pair.split("#", 1)[1]


def _close_row(table, modality: str, row: dict, final: str) -> bool:
    """Conditionally move one open/decided row to `final`; False if it was not (or no longer) closable."""
    if row.get("status") not in _SUPERSEDABLE:
        return False
    try:
        table.update_item(
            Key={"modality": modality, "pair": row["pair"]},
            UpdateExpression="SET #s = :final",
            ConditionExpression="#s IN (:open, :decided)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":final": final, ":open": "open", ":decided": "decided"},
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return False


def _finish(table, modality: str, pair: str, final: str) -> dict:
    try:
        table.update_item(
            Key={"modality": modality, "pair": pair},
            UpdateExpression="SET #s = :final",
            ConditionExpression="#s = :decided",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":final": final, ":decided": "decided"},
        )
        return {"ok": True, "status": final}
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    row = table.get_item(Key={"modality": modality, "pair": pair}, ConsistentRead=True).get("Item")
    return {"ok": False, "status": row.get("status") if row else None}


def _rows(table, modality: str):
    kwargs = {"KeyConditionExpression": Key("modality").eq(modality), "ConsistentRead": True}
    while True:
        page = table.query(**kwargs)
        yield from page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
