"""EventBridge → GitHub: tell the app repo a new model is ready to ship as a shadow.

Triggered by "SageMaker Model Package State Change". The event detail mirrors
DescribeModelPackage, so no SageMaker call is needed. The training pipeline must set
CustomerMetadataProperties: modality, artifacts_uri, metrics (JSON string).
"""
import json
import logging
import os
import re

from common.github import DEFAULT_API_URL, send_dispatch
from common.secrets import get_secret_string

log = logging.getLogger()
log.setLevel(logging.INFO)

MODALITIES = ("heart", "lung", "ear", "skin")
PENDING = "PendingManualApproval"
COMPLETED = "Completed"
EVENT_TYPE = "model-shadow"


def handler(event: dict, context) -> dict:
    detail = event.get("detail", {})
    status = detail.get("ModelApprovalStatus")
    group = detail.get("ModelPackageGroupName")
    if status != PENDING:
        return {"dispatched": False, "reason": f"status {status}"}
    if group not in _managed_groups():
        return {"dispatched": False, "reason": f"group {group} not managed"}
    package_status = detail.get("ModelPackageStatus")
    if package_status != COMPLETED:
        # Registration emits several state changes; only the finished package is released.
        return {"dispatched": False, "reason": f"package {package_status}"}
    stage = (detail.get("CustomerMetadataProperties") or {}).get("stage")
    if stage:
        # Workflows set stage after the first dispatch; their updates must not re-dispatch.
        return {"dispatched": False, "reason": f"already staged as {stage}"}

    payload = _payload(detail)
    token = get_secret_string(os.environ["GITHUB_TOKEN_SECRET_ARN"])
    send_dispatch(
        os.environ["GITHUB_REPO"],
        EVENT_TYPE,
        payload,
        token,
        api_url=os.environ.get("GITHUB_API_URL") or DEFAULT_API_URL,
    )
    log.info(json.dumps({
        "action": "dispatch",
        "modality": payload["modality"],
        "version": payload["version"],
        "package_arn": payload["package_arn"],
    }))
    return {"dispatched": True, "reason": f"{EVENT_TYPE} sent"}


def _managed_groups() -> set[str]:
    return {g.strip() for g in os.environ.get("MODEL_GROUPS", "").split(",") if g.strip()}


def _payload(detail: dict) -> dict:
    meta = detail.get("CustomerMetadataProperties") or {}
    modality = meta.get("modality")
    if modality not in MODALITIES:
        raise ValueError(f"CustomerMetadataProperties.modality must be one of {MODALITIES}, got {modality!r}")
    artifacts_uri = meta.get("artifacts_uri", "")
    if not re.match(rf"^s3://[^/]+/models/{modality}/.+", artifacts_uri):
        raise ValueError(f"CustomerMetadataProperties.artifacts_uri must be s3://<bucket>/models/{modality}/...")
    return {
        "modality": modality,
        "version": str(detail["ModelPackageVersion"]),
        "package_arn": detail["ModelPackageArn"],
        "artifacts_uri": artifacts_uri,
        "metrics": _metrics(meta.get("metrics")),
    }


def _metrics(raw) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        log.warning("model package metrics is not valid JSON; sending empty metrics")
        return {}
    if not isinstance(value, dict):
        log.warning("model package metrics is not a JSON object; sending empty metrics")
        return {}
    return value
