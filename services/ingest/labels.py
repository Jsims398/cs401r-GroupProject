"""POST /exams/{examId}/label — clinician label for a saved exam.

Every valid label is kept in S3 (app-uploads/labeled/) as training data. Labels on exams with a
shadow result also count toward that version pair's trial; when the rule decides, the ML
engineer is emailed via SNS exactly once (promote or retire recommendation).
"""
import json
import logging
import os
from dataclasses import dataclass

from ingest.validation import LabelRequest, validate_label
from shadow_trials import store
from shadow_trials.report import decision_message
from shadow_trials.scoring import Rule, outcome

log = logging.getLogger()


@dataclass(frozen=True)
class LabelSettings:
    outcomes_table: str
    trials_table: str
    rule: Rule
    alert_topic_arn: str
    model_admin_function: str

    @classmethod
    def from_env(cls) -> "LabelSettings":
        return cls(
            outcomes_table=os.environ["OUTCOMES_TABLE"],
            trials_table=os.environ["TRIALS_TABLE"],
            rule=Rule(int(os.environ["N_MIN"]), int(os.environ["N_MAX"]), float(os.environ["P_MAX"])),
            alert_topic_arn=os.environ["ALERT_TOPIC_ARN"],
            model_admin_function=os.environ["MODEL_ADMIN_FUNCTION"],
        )


def post_label(exam_id: str, body: dict, deps) -> dict:
    s: LabelSettings = deps.settings
    req = validate_label(exam_id, body)
    out = outcome(req.truth_label, req.current_label, req.shadow_label) if req.pair else None
    result = store.record_outcome(deps.ddb, s.outcomes_table, s.trials_table, req, out)
    _write_label_json(deps.s3, deps.bucket, req, body)

    decision = "open"
    if req.pair:
        # Also on duplicates: a retried label re-sends an alert that failed earlier.
        decided = store.try_decide(deps.ddb, s.trials_table, s.outcomes_table, req.modality, req.pair, s.rule)
        if decided:
            try:
                subject, message = decision_message(decided["decision"], decided["payload"], s.model_admin_function)
                deps.notify(s.alert_topic_arn, subject, message)
            except Exception:
                store.reopen(deps.ddb, s.trials_table, req.modality, req.pair)
                raise
            store.mark_dispatched(deps.ddb, s.trials_table, req.modality, req.pair)
            decision = decided["decision"]

    counted = result == "counted"
    log.info(json.dumps({"action": "label", "examId": req.exam_id, "modality": req.modality,
                         "counted": counted, "decision": decision}))
    return {"examId": req.exam_id, "counted": counted, "decision": decision}


def _write_label_json(s3, bucket: str, req: LabelRequest, body: dict) -> None:
    record = {
        "examId": req.exam_id,
        "modality": req.modality,
        "truthLabel": req.truth_label,
        "truthSource": req.truth_source,
        "reviewerId": req.reviewer_id,
        "labeledAtMs": req.labeled_at_ms,
        "modelVersion": req.model_version,
        "current": body.get("current"),
        "shadowModelVersion": req.shadow_version,
        "shadow": body.get("shadow"),
    }
    s3.put_object(
        Bucket=bucket,
        Key=f"app-uploads/labeled/{req.modality}/{req.exam_id}/label.json",
        Body=json.dumps(record).encode(),
        ContentType="application/json",
    )
