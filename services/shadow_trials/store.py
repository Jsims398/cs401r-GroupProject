"""DynamoDB storage for clinician-label outcomes and per-version-pair trial tallies.

Tables (names come from settings):
  outcomes  PK examId. One item per labeled exam; `trial` = "<modality>#<current>#<shadow>"
            (absent when the exam had no shadow result). GSI `trial-index` on `trial`.
  trials    PK modality, SK pair ("<current>#<shadow>"). Four outcome counters + status.

Only rows with status "open" count new labels. A decision moves open -> decided exactly once
(conditional update); reopen() undoes it when the SNS alert fails.
"""
import time

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from ingest.errors import LabelConflict, TransientConflict
from shadow_trials.scoring import OUTCOMES, Rule, decide, mcnemar_exact_p

OPEN, DECIDED = "open", "decided"
GSI = "trial-index"
# A decided row with no successful dispatch after this long (Lambda died mid-dispatch) is re-sent.
STALE_DECISION_S = 120
_TRANSIENT = {"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded", "RequestLimitExceeded"}


def trial_key(modality: str, pair: str) -> str:
    return f"{modality}#{pair}"


def closed_key(shadow_version: str) -> str:
    """Sort key of the tombstone row model_admin writes when a shadow version is closed."""
    return f"~closed#{shadow_version}"


def record_outcome(ddb, outcomes_table: str, trials_table: str, req, out) -> str:
    """Stores the label outcome; returns "counted", "duplicate" or "not_counted".

    Raises LabelConflict (409) when the exam already has a label that may not be replaced
    (only review -> confirmed, for the same modality and version pair), and TransientConflict
    (503, retry) when DynamoDB cancels the write for a temporary reason.
    """
    outcomes = ddb.Table(outcomes_table)
    existing = outcomes.get_item(Key={"examId": req.exam_id}, ConsistentRead=True).get("Item")
    relabel = False
    if existing:
        if not _same_exam(existing, req):
            raise LabelConflict("this exam was labeled with a different modality or model versions")
        if _same_label(existing, req):
            return "duplicate"
        if not (existing.get("truthSource") == "review" and req.truth_source == "confirmed"):
            raise LabelConflict("this exam already has a label that cannot be changed")
        relabel = True

    put = _put_outcome(outcomes_table, req, out, relabel)
    old = existing.get("outcome") if relabel else None
    if not req.pair or old == out:
        return _put_only(ddb, put, req)

    row = _trial_row(ddb, trials_table, req.modality, req.pair)
    if row and row.get("status") != OPEN:
        _put_only(ddb, put, req)
        return "not_counted"

    update = _count_update(trials_table, req.modality, req.pair, out, old)
    not_closed = _not_closed_check(trials_table, req.modality, req.shadow_version)
    client = ddb.meta.client
    try:
        client.transact_write_items(TransactItems=[put, update, not_closed])
    except client.exceptions.TransactionCanceledException as e:
        codes = [r.get("Code") for r in e.response.get("CancellationReasons", [])]
        if _TRANSIENT & set(codes):
            raise TransientConflict("busy, please retry") from None
        if codes[:1] == ["ConditionalCheckFailed"]:
            # Another request wrote this exam first: same label is a duplicate, else locked.
            return _resolve_lost_race(outcomes, req)
        if "ConditionalCheckFailed" in codes[1:]:
            # Trial row stopped being open, or its shadow was closed (tombstone), in the meantime.
            _put_only(ddb, put, req)
            return "not_counted"
        raise TransientConflict("busy, please retry") from None
    return "counted"


def try_decide(ddb, trials_table: str, outcomes_table: str, modality: str, pair: str, rule: Rule,
               now_s: int | None = None):
    """Claims the dispatch for a row; returns {"decision", "event_type", "payload"} or None.

    An open row is decided when the rule says so (exactly one caller wins). A decided row whose
    dispatch never succeeded is re-claimed after STALE_DECISION_S, so a Lambda that died between
    deciding and dispatching cannot strand the trial.
    """
    now = int(now_s if now_s is not None else time.time())
    row = _trial_row(ddb, trials_table, modality, pair)
    if not row:
        return None
    counts = {o: int(row.get(o, 0)) for o in OUTCOMES}
    status = row.get("status")
    if status == OPEN:
        decision = decide(counts, rule)
        if decision == "open":
            return None
        claimed = _conditional_set(ddb, trials_table, modality, pair,
                                   "SET #s = :decided, decision = :d, decidedAt = :now",
                                   "#s = :open", {":decided": DECIDED, ":open": OPEN, ":d": decision, ":now": now})
    elif status == DECIDED and "dispatchedAt" not in row and now - int(row.get("decidedAt", 0)) > STALE_DECISION_S:
        decision = row["decision"]
        claimed = _conditional_set(ddb, trials_table, modality, pair, "SET decidedAt = :now",
                                   "#s = :decided AND decidedAt = :old AND attribute_not_exists(dispatchedAt)",
                                   {":decided": DECIDED, ":now": now, ":old": row.get("decidedAt", 0)})
    else:
        return None
    if not claimed:
        return None
    return {
        "decision": decision,
        "event_type": f"model-{decision}",
        "payload": _payload(ddb, outcomes_table, modality, pair, counts),
    }


def mark_dispatched(ddb, trials_table: str, modality: str, pair: str, now_s: int | None = None) -> None:
    """Records that SNS accepted the decision alert (stops stale re-sends)."""
    ddb.Table(trials_table).update_item(
        Key={"modality": modality, "pair": pair},
        UpdateExpression="SET dispatchedAt = :now",
        ExpressionAttributeValues={":now": int(now_s if now_s is not None else time.time())},
    )


def reopen(ddb, trials_table: str, modality: str, pair: str) -> None:
    """decided -> open, so the next label retries an alert that failed."""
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

def _same_exam(existing: dict, req) -> bool:
    """A relabel or retry must describe the same exam: modality and version pair."""
    expected_trial = trial_key(req.modality, req.pair) if req.pair else None
    return existing.get("modality") == req.modality and existing.get("trial") == expected_trial


def _same_label(existing: dict, req) -> bool:
    return (existing.get("truthLabel"), existing.get("truthSource"), existing.get("reviewerId")) == (
        req.truth_label, req.truth_source, req.reviewer_id)


def _resolve_lost_race(outcomes, req) -> str:
    current = outcomes.get_item(Key={"examId": req.exam_id}, ConsistentRead=True).get("Item")
    if current and _same_exam(current, req) and _same_label(current, req):
        return "duplicate"
    raise LabelConflict("this exam already has a label that cannot be changed")


def _conditional_set(ddb, table: str, modality: str, pair: str, update: str, condition: str, values: dict) -> bool:
    kwargs = {
        "Key": {"modality": modality, "pair": pair},
        "UpdateExpression": update,
        "ConditionExpression": condition,
        "ExpressionAttributeValues": values,
    }
    if "#s" in update + condition:
        kwargs["ExpressionAttributeNames"] = {"#s": "status"}
    try:
        ddb.Table(table).update_item(**kwargs)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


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


def _put_only(ddb, put: dict, req) -> str:
    """Stores the outcome item without touching counters; returns "not_counted" or "duplicate"."""
    try:
        ddb.meta.client.put_item(**put["Put"])
        return "not_counted"
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return _resolve_lost_race(ddb.Table(put["Put"]["TableName"]), req)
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


def _not_closed_check(table: str, modality: str, shadow_version: str) -> dict:
    return {"ConditionCheck": {
        "TableName": table,
        "Key": {"modality": modality, "pair": closed_key(shadow_version)},
        "ConditionExpression": "attribute_not_exists(#p)",
        "ExpressionAttributeNames": {"#p": "pair"},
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
