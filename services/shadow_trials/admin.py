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

log = logging.getLogger()
log.setLevel(logging.INFO)

_FINAL = {"mark_promoted": "promoted", "mark_retired": "retired"}
_SUPERSEDABLE = ("open", "decided")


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
    superseded = []
    for row in _rows(table, modality):
        if row["pair"] == keep_pair or row.get("status") not in _SUPERSEDABLE:
            continue
        try:
            table.update_item(
                Key={"modality": modality, "pair": row["pair"]},
                UpdateExpression="SET #s = :superseded",
                ConditionExpression="#s IN (:open, :decided)",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":superseded": "superseded", ":open": "open", ":decided": "decided"},
            )
            superseded.append(row["pair"])
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    return {"superseded": superseded}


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
