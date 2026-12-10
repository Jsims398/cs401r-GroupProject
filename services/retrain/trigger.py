"""Scheduled check: start retraining a modality once enough new clinician labels have arrived.

Design: docs/architecture.md §15. Runs every hour (EventBridge schedule). For each modality it
counts usable labelled exams (services/retrain/feedback.py) that were not in the snapshot of the
last training run. At RETRAIN_THRESHOLD or more it snapshots them and starts the SageMaker
pipeline `<PIPELINE_PREFIX>-<modality>`, unless one of these holds (then it waits for a later hour):

  no_pipeline          the pipeline is not deployed yet
  candidate_in_review  a model of this modality is still PendingManualApproval (shadow PR, trial
                       or promote PR not finished); a new candidate would supersede its trial
  gpu_busy             any DxAI pipeline is running: the account allows one GPU training job at a time
  dry_run              START_PIPELINES is not "true"

At most one pipeline is started per run, for the same GPU reason.
"""
import datetime as dt
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable

import boto3
from botocore.exceptions import ClientError

from retrain import feedback

log = logging.getLogger()
log.setLevel(logging.INFO)

PENDING = "PendingManualApproval"
SNAPSHOT_PARAMETER = "FeedbackSnapshotUri"


@dataclass
class Deps:
    s3: Any
    sm: Any
    sns: Any
    data_bucket: str
    prefix: str                                   # ai-for-life-dev: pipelines and model groups are <prefix>-<modality>
    modalities: tuple = ("heart", "lung", "ear", "skin")
    threshold: int = 20
    sources: frozenset = frozenset({"confirmed", "review"})
    start_pipelines: bool = False
    topic_arn: str = ""
    caller: str = "retrain-trigger"
    now: Callable[[], dt.datetime] = field(default=lambda: dt.datetime.now(dt.timezone.utc))


def default_deps() -> Deps:
    region = os.environ.get("AWS_REGION", "us-east-2")
    return Deps(
        s3=boto3.client("s3", region_name=region),
        sm=boto3.client("sagemaker", region_name=region),
        sns=boto3.client("sns", region_name=region),
        data_bucket=os.environ["DATA_BUCKET"],
        prefix=os.environ["NAME_PREFIX"],
        modalities=tuple(m for m in os.environ.get("MODALITIES", "heart,lung,ear,skin").split(",") if m),
        threshold=int(os.environ.get("RETRAIN_THRESHOLD", "20")),
        sources=frozenset(s for s in os.environ.get("COUNT_SOURCES", "confirmed,review").split(",") if s),
        start_pipelines=os.environ.get("START_PIPELINES", "false").lower() == "true",
        topic_arn=os.environ.get("ALERT_TOPIC_ARN", ""),
        caller=os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "retrain-trigger"),
    )


_deps: Deps | None = None


def handler(event: dict, context, deps: Deps | None = None) -> dict:
    global _deps
    if deps is None:
        _deps = _deps or default_deps()
        deps = _deps
    gpu_busy = any(_executing(deps, m) for m in deps.modalities)
    results = {}
    for modality in deps.modalities:
        try:
            results[modality] = check_modality(modality, deps, gpu_busy)
        except Exception as err:  # one modality failing must not stop the others
            log.exception("retrain check failed for %s", modality)
            results[modality] = {"action": "error", "error": f"{type(err).__name__}: {err}"}
            _notify(deps, f"DxAI retrain check failed: {modality}", f"{type(err).__name__}: {err}")
        if results[modality].get("action") == "started":
            gpu_busy = True
    log.info(json.dumps({"action": "retrain_check", "results": results}))
    return results


def check_modality(modality: str, deps: Deps, gpu_busy: bool) -> dict:
    cases, raw, skipped = feedback.usable_cases(deps.s3, deps.data_bucket, modality, deps.sources)
    last_name, last_ids = feedback.last_started_snapshot(deps.s3, deps.data_bucket, modality)
    new_ids = sorted(set(cases) - last_ids)
    result = {"usable": len(cases), "new": len(new_ids), "threshold": deps.threshold,
              "last_snapshot": last_name, "skipped": skipped}
    if len(new_ids) < deps.threshold:
        return {**result, "action": "wait"}

    pipeline = f"{deps.prefix}-{modality}"
    if not _pipeline_exists(deps, pipeline):
        return {**result, "action": "no_pipeline"}
    if _pending_candidate(deps, f"{deps.prefix}-{modality}"):
        return {**result, "action": "candidate_in_review"}
    if gpu_busy:
        return {**result, "action": "gpu_busy"}
    if not deps.start_pipelines:
        return {**result, "action": "dry_run"}

    now = deps.now()
    name = feedback.snapshot_name(now)
    manifest = feedback.write_snapshot(deps.s3, deps.data_bucket, modality, cases, raw, name, skipped,
                                       deps.caller, now)
    uri = f"s3://{deps.data_bucket}/{feedback.snapshot_root(modality)}{name}/"
    execution_arn = deps.sm.start_pipeline_execution(
        PipelineName=pipeline,
        PipelineExecutionDisplayName=f"auto-{name}",
        PipelineExecutionDescription=f"{len(new_ids)} new labelled exams since {last_name or 'the start'}",
        PipelineParameters=[{"Name": SNAPSHOT_PARAMETER, "Value": uri}],
        ClientRequestToken=f"auto-retrain-{modality}-{name}",
    )["PipelineExecutionArn"]
    feedback.mark_started(deps.s3, deps.data_bucket, modality, name, {
        "pipeline_execution_arn": execution_arn,
        "snapshot": uri,
        "files_sha256": manifest["files_sha256"],
        "cases": len(cases),
        "new_cases": len(new_ids),
        "started_at": now.isoformat(timespec="seconds"),
    })
    _notify(deps, f"DxAI retraining started: {modality}",
            f"{len(new_ids)} new labelled exams (threshold {deps.threshold}), {len(cases)} in total.\n"
            f"Snapshot: {uri} (version {manifest['files_sha256'][:12]})\n"
            f"Pipeline execution: {execution_arn}\n\n"
            "If the new model beats the live one it is registered as PendingManualApproval and the "
            "shadow-release flow takes over. Nothing reaches phones without a person approving it.")
    return {**result, "action": "started", "snapshot": uri, "execution_arn": execution_arn}


def _pipeline_exists(deps: Deps, pipeline: str) -> bool:
    try:
        deps.sm.describe_pipeline(PipelineName=pipeline)
        return True
    except ClientError as err:
        if err.response["Error"]["Code"] in ("ResourceNotFound", "ValidationException"):
            return False
        raise


def _executing(deps: Deps, modality: str) -> bool:
    try:
        page = deps.sm.list_pipeline_executions(PipelineName=f"{deps.prefix}-{modality}",
                                                SortBy="CreationTime", SortOrder="Descending", MaxResults=10)
    except ClientError as err:
        if err.response["Error"]["Code"] in ("ResourceNotFound", "ValidationException"):
            return False
        raise
    return any(e.get("PipelineExecutionStatus") == "Executing" for e in page.get("PipelineExecutionSummaries", []))


def _pending_candidate(deps: Deps, group: str) -> bool:
    page = deps.sm.list_model_packages(ModelPackageGroupName=group, ModelApprovalStatus=PENDING, MaxResults=1)
    return bool(page.get("ModelPackageSummaryList"))


def _notify(deps: Deps, subject: str, message: str) -> None:
    if not deps.topic_arn:
        return
    try:
        deps.sns.publish(TopicArn=deps.topic_arn, Subject=subject[:100], Message=message)
    except ClientError:
        log.exception("could not send notification %r", subject)
