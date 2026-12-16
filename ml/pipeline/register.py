"""Register step (docs/architecture.md §6.5): a model that passed the gate -> PendingManualApproval.

A model that failed the gate is not registered and the step still succeeds: a rejection is an expected
outcome, not an error, so it must not look like a crash (a Failed execution, the failure alerts).
The reasons are in the result and in evaluation.json (curated into model_evaluations).

Also copies the app's files out of model.tar.gz into models/<modality>/runs/<job>/app/, the folder
`artifacts_uri` points at, so the shadow-PR workflow can copy them into the app as they are.
Registering as PendingManualApproval starts the human part (dispatch Lambda -> shadow PR).
"""
import io
import re
import tarfile

from mlcommon import parse_s3_uri

APP_FILE = re.compile(r"^[A-Za-z0-9_.-]+(\.onnx|\.onnx\.data|_spec\.json)$")
_META_BAD = re.compile(r"[^\w .:/=+\-@]")


def meta_value(value) -> str:
    """CustomerMetadataProperties values: 1-256 of letters, digits, spaces and _.:/=+-@."""
    text = _META_BAD.sub("-", str(value)).strip() or "none"
    return text[:256]


def flat_metrics(evaluation: dict) -> str:
    m = evaluation["candidate"]["metrics"]
    parts = [f"{k}={v:.4f}" if isinstance(v, float) else f"{k}={v}" for k, v in m.items()]
    boot = evaluation["bootstrap"].get(evaluation["primary_metric"], {})
    if "diff_ci95" in boot:
        lo, hi = boot["diff_ci95"]
        parts.append(f"diff_ci95={lo:.4f}..{hi:.4f}")
    return meta_value(" ".join(parts))


def copy_app_files(s3, model_uri: str) -> str:
    """Extract the app files from model.tar.gz into a sibling app/ folder; return its s3:// URI."""
    bucket, key = parse_s3_uri(model_uri)
    run_prefix = key.rsplit("/output/", 1)[0] if "/output/" in key else key.rsplit("/", 1)[0]
    app_prefix = f"{run_prefix}/app/"
    blob = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    copied = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
        for member in tar.getmembers():
            name = member.name.removeprefix("./")
            if member.isreg() and "/" not in name and APP_FILE.match(name):
                s3.put_object(Bucket=bucket, Key=app_prefix + name, Body=tar.extractfile(member).read())
                copied.append(name)
    if not any(n.endswith(".onnx") for n in copied):
        raise ValueError(f"no .onnx at the top level of {model_uri}")
    return f"s3://{bucket}/{app_prefix}"


def register(sm, s3, evaluation: dict, *, modality: str, group: str, model_uri: str, evaluation_uri: str,
             image_uri: str, execution_arn: str, git_sha: str, training_image: str = "",
             feature_group: str = "") -> dict:
    if evaluation.get("quick"):
        return {"registered": False, "reason": "Quick run: evaluated, never registered"}
    if not evaluation["gate"]["passed"]:
        return {"registered": False, "reason": "gate failed: " + "; ".join(evaluation["gate"]["reasons"])}

    artifacts_uri = copy_app_files(s3, model_uri)
    champion = evaluation.get("champion") or {}
    props = {
        "source": "pipeline",
        "modality": modality,
        "artifacts_uri": artifacts_uri,
        "metrics": flat_metrics(evaluation),
        "git_sha": git_sha,
        "pipeline_execution_arn": execution_arn,
        "champion": champion.get("arn") or "none",
        "needs_code_changes": str(evaluation.get("needs_code_changes", False)).lower(),
        "image_uri": image_uri,
        "training_image": training_image or "unknown",
        # the training samples: this feature group's records with pipeline_execution_id = the execution's ID
        "feature_group": feature_group or "none",
    }
    for source, version in (evaluation.get("data_sources") or {}).items():
        props[f"data_{source}"] = version
    props = {meta_value(k)[:128]: meta_value(v) for k, v in props.items()}

    arn = sm.create_model_package(
        ModelPackageGroupName=group,
        ModelPackageDescription=f"{modality} candidate from {execution_arn.rsplit('/', 1)[-1]}: "
                                f"{props['metrics']}",
        ModelApprovalStatus="PendingManualApproval",
        InferenceSpecification={
            "Containers": [{"Image": image_uri, "ModelDataUrl": model_uri}],
            "SupportedContentTypes": ["application/json"],
            "SupportedResponseMIMETypes": ["application/json"],
        },
        ModelMetrics={"ModelQuality": {"Statistics": {"ContentType": "application/json", "S3Uri": evaluation_uri}}},
        CustomerMetadataProperties=props,
    )["ModelPackageArn"]
    return {"registered": True, "model_package_arn": arn, "artifacts_uri": artifacts_uri}
