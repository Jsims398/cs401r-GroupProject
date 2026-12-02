"""DynamoDB storage for clinician-label outcomes and per-version-pair trial tallies.

Tables (names come from settings):
  outcomes  PK examId. One item per labeled exam; `trial` = "<modality>#<current>#<shadow>"
            (absent when the exam had no shadow result). GSI `trial-index` on `trial`.
  trials    PK modality, SK pair ("<current>#<shadow>"). Four outcome counters + status.

Only rows with status "open" count new labels. A decision moves open -> decided exactly once
(conditional update); reopen() undoes it when the GitHub dispatch fails.
"""
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from ingest.errors import LabelConflict
from shadow_trials.scoring import OUTCOMES, Rule, decide, mcnemar_exact_p

OPEN, DECIDED = "open", "decided"
GSI = "trial-index"


def trial_key(modality: str, pair: str) -> str:
    return f"{modality}#{pair}"


def record_outcome(ddb, outcomes_table: str, trials_table: str, req, out) -> str:
    """Stores the label outcome; returns "counted", "duplicate" or "not_counted".

    Raises LabelConflict when the exam already has a label that may not be replaced
    (only review -> confirmed is allowed).
    """
    outcomes = ddb.Table(outcomes_table)
    existing = outcomes.get_item(Key={"examId": req.exam_id}, ConsistentRead=True).get("Item")
    relabel = False
    if existing:
        if _same_label(existing, req):
            return "duplicate"
        if not (existing.get("truthSource") == "review" and req.truth_source == "confirmed"):
            raise LabelConflict("this exam already has a label that cannot be changed")
        relabel = True

    put = _put_outcome(outcomes_table, req, out, relabel)
    old = existing.get("outcome") if relabel else None
    if not req.pair or old == out:
        _put_only(ddb, put)
        return "not_counted"

    row = _trial_row(ddb, trials_table, req.modality, req.pair)
    if row and row.get("status") != OPEN:
        _put_only(ddb, put)
        return "not_counted"

    update = _count_update(trials_table, req.modality, req.pair, out, old)
    client = ddb.meta.client
    try:
        client.transact_write_items(TransactItems=[put, update])
    except client.exceptions.TransactionCanceledException:
        row = _trial_row(ddb, trials_table, req.modality, req.pair)
        if row and row.get("status") != OPEN:
            _put_only(ddb, put)
            return "not_counted"
        raise LabelConflict("the label changed at the same time; retry") from None
    return "counted"


def try_decide(ddb, trials_table: str, outcomes_table: str, modality: str, pair: str, rule: Rule):
    """Moves an open row to decided when the rule says so; returns the dispatch or None.

    Returns {"decision", "event_type", "payload"} for exactly one caller per row.
    """
    row = _trial_row(ddb, trials_table, modality, pair)
    if not row or row.get("status") != OPEN:
        return None
    counts = {o: int(row.get(o, 0)) for o in OUTCOMES}
    decision = decide(counts, rule)
    if decision == "open":
        return None
    try:
        ddb.Table(trials_table).update_item(
            Key={"modality": modality, "pair": pair},
            UpdateExpression="SET #s = :decided, decision = :d",
            ConditionExpression="#s = :open",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":decided": DECIDED, ":open": OPEN, ":d": decision},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return None
        raise
    return {
        "decision": decision,
        "event_type": f"model-{decision}",
        "payload": _payload(ddb, outcomes_table, modality, pair, counts),
    }


def reopen(ddb, trials_table: str, modality: str, pair: str) -> None:
    """decided -> open, so the next label retries a dispatch that failed."""
    try:
        ddb.Table(trials_table).update_item(
            Key={"modality": modality, "pair": pair},
            UpdateExpression="SET #s = :open REMOVE decision",
            ConditionExpression="#s = :decided",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":open": OPEN, ":decided": DECIDED},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


# ── helpers ──────────────────────────────────────────────────────────────────

def _same_label(existing: dict, req) -> bool:
    return (existing.get("truthLabel"), existing.get("truthSource"), existing.get("reviewerId")) == (
        req.truth_label, req.truth_source, req.reviewer_id)


def _put_outcome(table: str, req, out, relabel: bool) -> dict:
    item = {
        "examId": req.exam_id,
        "modality": req.modality,
        "truthLabel": req.truth_label,
        "truthSource": req.truth_source,
        "reviewerId": req.reviewer_id,
        "labeledAtMs": req.labeled_at_ms,
        "modelVersion": req.model_version,
    }
    if req.pair:
        item.update(shadowModelVersion=req.shadow_version, outcome=out,
                    trial=trial_key(req.modality, req.pair))
    put = {"TableName": table, "Item": item}
    if relabel:
        put.update(ConditionExpression="truthSource = :review",
                   ExpressionAttributeValues={":review": "review"})
    else:
        put["ConditionExpression"] = "attribute_not_exists(examId)"
    return {"Put": put}


def _put_only(ddb, put: dict) -> None:
    try:
        ddb.meta.client.put_item(**put["Put"])
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise LabelConflict("the label changed at the same time; retry") from None
        raise


def _count_update(table: str, modality: str, pair: str, new, old) -> dict:
    expression = "SET #s = if_not_exists(#s, :open) ADD #new :one"
    names = {"#s": "status", "#new": new}
    values = {":open": OPEN, ":one": 1}
    if old:
        expression += ", #old :minus"
        names["#old"] = old
        values[":minus"] = -1
    return {"Update": {
        "TableName": table,
        "Key": {"modality": modality, "pair": pair},
        "UpdateExpression": expression,
        "ConditionExpression": "attribute_not_exists(#s) OR #s = :open",
        "ExpressionAttributeNames": names,
        "ExpressionAttributeValues": values,
    }}


def _trial_row(ddb, table: str, modality: str, pair: str):
    return ddb.Table(table).get_item(Key={"modality": modality, "pair": pair}, ConsistentRead=True).get("Item")


def _payload(ddb, outcomes_table: str, modality: str, pair: str, counts: dict) -> dict:
    current_version, shadow_version = pair.split("#", 1)
    by_source = {s: dict.fromkeys(OUTCOMES, 0) for s in ("confirmed", "review")}
    by_reviewer: dict[str, dict] = {}
    for item in _outcome_items(ddb, outcomes_table, trial_key(modality, pair)):
        o = item.get("outcome")
        if o not in OUTCOMES:
            continue
        by_source.setdefault(item["truthSource"], dict.fromkeys(OUTCOMES, 0))[o] += 1
        r = by_reviewer.setdefault(item["reviewerId"], {"n": 0, "only_current_right": 0, "only_shadow_right": 0})
        r["n"] += 1
        if o in r:
            r[o] += 1
    return {
        "modality": modality,
        "current_version": current_version,
        "shadow_version": shadow_version,
        "n": sum(counts.values()),
        **counts,
        "p_value": mcnemar_exact_p(counts["only_current_right"], counts["only_shadow_right"]),
        "by_source": by_source,
        "by_reviewer": by_reviewer,
    }


def _outcome_items(ddb, table: str, trial: str):
    """All outcomes of one trial (GSI reads are eventually consistent; counts come from the row)."""
    kwargs = {"IndexName": GSI, "KeyConditionExpression": Key("trial").eq(trial)}
    while True:
        page = ddb.Table(table).query(**kwargs)
        yield from page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
