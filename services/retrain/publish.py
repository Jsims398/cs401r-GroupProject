"""Approved model package -> the bundle phones download (models/<modality>/current.json).

Design: docs/architecture.md §6.6 and §15. Triggered by "SageMaker Model Package State Change".
A package is published only when ALL of these hold, so a person's approval is always the last step:

  * ModelApprovalStatus is Approved (set by the promote-PR workflow, or by a person in the console)
  * CustomerMetadataProperties.source == "pipeline" (the app's baseline-1 packages are skipped)
  * it has not been published yet (no published_version) and stage is not "retired"
  * its classes / heads / outputs match the live model's spec (otherwise the app needs a code change)

It writes the same layout as scripts/publish-model.sh, which stays the manual tool and is how to
roll back (`publish-model.sh --rollback <modality> <version>`):

  models/<modality>/<version>/<modality>-<version>.tar.bz2   flat: *.onnx, *.onnx.data, *_spec.json
  models/<modality>/<version>/publish.json
  models/<modality>/current.json                             only when PUBLISH_MODE=pointer

PUBLISH_MODE: shadow (default; stage the bundle, then ask the model-admin Lambda to start a shadow
trial for it, so phones keep the current model until a person promotes the winner) | pointer (phones
get it at once) | stage (bundle + publish.json only; a person runs publish-model.sh --rollback
<modality> <version> to point phones at it) | off (report only).
"""
import datetime as dt
import hashlib
import io
import json
import logging
import os
import re
import tarfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import boto3
from botocore.exceptions import ClientError
from shadow_trials.report import _command

log = logging.getLogger()
log.setLevel(logging.INFO)

APPROVED = "Approved"
COMPLETED = "Completed"
MODES = ("shadow", "pointer", "stage", "off")
MAX_MODEL_BYTES = 200 * 1024 * 1024
APP_FILE = re.compile(r"^[A-Za-z0-9_.-]+(\.onnx|\.onnx\.data|_spec\.json)$")
SPEC_KEYS = ("classes", "num_classes", "heads", "outputs")      # what the app's code depends on
_MISSING = ("404", "NoSuchKey", "NotFound")


class Skip(Exception):
    """Not an error: this event is not a publish."""


class Blocked(Exception):
    """A person has to act: the package was approved but cannot be published automatically."""


@dataclass
class Deps:
    s3: Any
    sm: Any
    sns: Any
    artifacts_bucket: str
    groups: frozenset
    mode: str = "shadow"
    topic_arn: str = ""
    lam: Any = None                 # boto3 Lambda client; only shadow mode calls it
    admin_function: str = ""        # model_admin Lambda name (env MODEL_ADMIN_FUNCTION)
    now: Callable[[], dt.datetime] = field(default=lambda: dt.datetime.now(dt.timezone.utc))


def default_deps() -> Deps:
    region = os.environ.get("AWS_REGION", "us-east-2")
    mode = os.environ.get("PUBLISH_MODE", "shadow")
    if mode not in MODES:
        raise ValueError(f"PUBLISH_MODE must be one of {MODES}")
    return Deps(
        s3=boto3.client("s3", region_name=region),
        sm=boto3.client("sagemaker", region_name=region),
        sns=boto3.client("sns", region_name=region),
        lam=boto3.client("lambda", region_name=region),
        admin_function=os.environ.get("MODEL_ADMIN_FUNCTION", ""),
        artifacts_bucket=os.environ["ARTIFACTS_BUCKET"],
        groups=frozenset(g for g in os.environ.get("MODEL_GROUPS", "").split(",") if g),
        mode=mode,
        topic_arn=os.environ.get("ALERT_TOPIC_ARN", ""),
    )


_deps: Deps | None = None


def handler(event: dict, context, deps: Deps | None = None) -> dict:
    global _deps
    if deps is None:
        _deps = _deps or default_deps()
        deps = _deps
    detail = event.get("detail") or {}
    arn = detail.get("ModelPackageArn", "")
    try:
        result = publish(detail, deps)
    except Skip as why:
        result = {"published": False, "reason": str(why)}
    except Blocked as why:
        result = {"published": False, "blocked": True, "reason": str(why)}
        _notify(deps, "DxAI model approved but NOT published", f"{arn}\n\n{why}")
    except Exception as err:
        log.exception("publish failed for %s", arn)
        _notify(deps, "DxAI model publish FAILED", f"{arn}\n\n{type(err).__name__}: {err}")
        raise
    log.info(json.dumps({"action": "publish", "package_arn": arn, **result}))
    return result


def publish(detail: dict, deps: Deps) -> dict:
    if detail.get("ModelApprovalStatus") != APPROVED:
        raise Skip(f"status {detail.get('ModelApprovalStatus')}")
    if detail.get("ModelPackageGroupName") not in deps.groups:
        raise Skip(f"group {detail.get('ModelPackageGroupName')} not managed")
    if detail.get("ModelPackageStatus") != COMPLETED:
        raise Skip(f"package {detail.get('ModelPackageStatus')}")

    # The event can be stale (several updates in a row): decide on the package as it is now.
    pkg = deps.sm.describe_model_package(ModelPackageName=detail["ModelPackageArn"])
    meta = pkg.get("CustomerMetadataProperties") or {}
    if pkg.get("ModelApprovalStatus") != APPROVED:
        raise Skip(f"status is now {pkg.get('ModelApprovalStatus')}")
    if meta.get("source") != "pipeline":
        raise Skip(f"source {meta.get('source')!r} is not a pipeline-trained model")
    if meta.get("published_version"):
        raise Skip(f"already published as {meta['published_version']}")
    if meta.get("stage") == "retired":
        raise Skip("stage is retired")
    modality = meta.get("modality", "")
    if pkg["ModelPackageGroupName"] != _group_for(deps, modality):
        raise Blocked(f"metadata modality {modality!r} does not match group {pkg['ModelPackageGroupName']}")
    package_version = str(pkg["ModelPackageVersion"])

    files = _app_files(deps, pkg, modality)
    spec_name, spec = _spec(files)
    live_version, live_spec = _live(deps, modality)
    if live_spec is not None:
        changed = {k for k in SPEC_KEYS if spec.get(k) != live_spec.get(k)}
        if changed:
            raise Blocked(f"spec {sorted(changed)} differ from the live model {live_version}; "
                          "the app may need a code change, so publish by hand with scripts/publish-model.sh")
    # Labels name a model by release_version; for pipeline models that is the package version.
    spec["release_version"] = package_version
    files[spec_name] = (json.dumps(spec, indent=2) + "\n").encode("utf-8")

    if deps.mode == "off":
        return {"published": False, "reason": "PUBLISH_MODE=off", "would_publish": package_version}

    lock = f"models/{modality}/_publish-locks/{package_version}"
    try:
        deps.s3.put_object(Bucket=deps.artifacts_bucket, Key=lock, Body=b"", IfNoneMatch="*")
    except ClientError as err:
        if err.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict", "412"):
            raise Skip("another invocation is publishing this package") from None
        raise
    try:
        return _write(deps, pkg, modality, package_version, files, spec, live_version)
    except Exception:
        deps.s3.delete_object(Bucket=deps.artifacts_bucket, Key=lock)  # let a retry try again
        raise


def _write(deps: Deps, pkg: dict, modality: str, package_version: str, files: dict, spec: dict,
           live_version) -> dict:
    version = _next_version(deps, modality, deps.now())
    bundle_name = f"{modality}-{version}.tar.bz2"
    bundle = _bundle(files)
    record = {
        "modality": modality,
        "version": version,
        "bundle": bundle_name,
        "sizeBytes": len(bundle),
        "sha256": hashlib.sha256(bundle).hexdigest(),
        "specVersion": str(spec.get("version", "")),
        "files": sorted(files),
    }
    base = f"models/{modality}/{version}/"
    deps.s3.put_object(Bucket=deps.artifacts_bucket, Key=base + bundle_name, Body=bundle,
                       ContentType="application/x-bzip2")
    deps.s3.put_object(Bucket=deps.artifacts_bucket, Key=base + "publish.json",
                       Body=json.dumps(record, indent=2).encode(), ContentType="application/json")
    pointed = deps.mode == "pointer"
    if pointed:
        pointer = {"modality": modality, "version": version, "publishedAt": int(time.time() * 1000),
                   **{k: record[k] for k in ("specVersion", "sizeBytes", "sha256", "bundle", "files")}}
        deps.s3.put_object(Bucket=deps.artifacts_bucket, Key=f"models/{modality}/current.json",
                           Body=json.dumps(pointer, indent=2).encode(), ContentType="application/json")

    shadow_trials = _start_shadow(deps, modality, version) if deps.mode == "shadow" else None
    deps.sm.update_model_package(
        ModelPackageArn=pkg["ModelPackageArn"],
        CustomerMetadataProperties={
            "published_version": version,
            "published_at": deps.now().isoformat(timespec="seconds"),
            "replaced_version": str(live_version or "none"),
            "published_mode": deps.mode,
        },
    )
    where = f"s3://{deps.artifacts_bucket}/{base}{bundle_name}"
    if shadow_trials is not None:
        _notify(deps, f"DxAI shadow trial started: {modality} {version}",
                _shadow_body(deps, modality, version, package_version, where, live_version, shadow_trials))
        return {"published": False, "staged": True, "shadow": True, "version": version,
                "package_version": package_version, "replaced_version": live_version}
    if pointed:
        body = (f"Phones now get {modality} {version} (model package version {package_version}).\n"
                f"Bundle: {where}\nReplaced: {live_version or 'nothing'}\n\n"
                f"Roll back: scripts/publish-model.sh --rollback {modality} {live_version}")
    else:
        body = (f"{modality} {version} (package {package_version}) is staged at {where} but phones do not "
                f"get it yet.\nTo ship it: scripts/publish-model.sh --rollback {modality} {version}")
    _notify(deps, f"DxAI model {'published' if pointed else 'staged'}: {modality} {version}", body)
    return {"published": pointed, "staged": True, "version": version, "package_version": package_version,
            "replaced_version": live_version}


def _start_shadow(deps: Deps, modality: str, version: str) -> list:
    """Ask model_admin to open shadow trials for the staged version; returns the replaced trial pairs."""
    if not deps.admin_function or deps.lam is None:
        raise RuntimeError("PUBLISH_MODE=shadow needs MODEL_ADMIN_FUNCTION")
    reply = deps.lam.invoke(FunctionName=deps.admin_function, InvocationType="RequestResponse",
                            Payload=json.dumps({"action": "publish_shadow", "modality": modality,
                                                "version": version}).encode())
    raw = reply["Payload"].read()
    try:
        result = json.loads(raw)
    except ValueError:
        result = {}
    if reply.get("FunctionError"):
        detail = result.get("errorMessage") if isinstance(result, dict) else None
        raise RuntimeError(f"{deps.admin_function} failed: {detail or raw[:300]!r}")
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise RuntimeError(f"{deps.admin_function} did not confirm publish_shadow: {raw[:300]!r}")
    return list(result.get("trials") or [])


def _shadow_body(deps: Deps, modality: str, version: str, package_version: str, where: str,
                 live_version, trials: list) -> str:
    replaced = ", ".join(trials) if trials else "none"
    promote = _command(deps.admin_function, "promote", modality, version)
    retire = _command(deps.admin_function, "retire", modality, version)
    return (f"{modality} {version} (package {package_version}) is staged at {where} and is now a SHADOW "
            f"trial. Phones keep {live_version or 'the current model'} until you promote it.\n"
            f"Shadow trials replaced: {replaced}\n\n"
            f"Promote (make it the current model):\n{promote}\n\n"
            f"Retire (drop it):\n{retire}")


def _group_for(deps: Deps, modality: str) -> str:
    matches = [g for g in deps.groups if g.endswith(f"-{modality}")] if modality else []
    return matches[0] if len(matches) == 1 else ""


def _app_files(deps: Deps, pkg: dict, modality: str) -> dict:
    """The phone's files from the package's model.tar.gz: top-level *.onnx, *.onnx.data, *_spec.json."""
    try:
        url = pkg["InferenceSpecification"]["Containers"][0]["ModelDataUrl"]
    except (KeyError, IndexError):
        raise Blocked("package has no ModelDataUrl") from None
    bucket, _, key = url.removeprefix("s3://").partition("/")
    if bucket != deps.artifacts_bucket or not key.startswith(f"models/{modality}/") \
            or key.startswith("models/baseline/"):
        raise Blocked(f"ModelDataUrl {url} is not under s3://{deps.artifacts_bucket}/models/{modality}/")
    size = deps.s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
    if size > MAX_MODEL_BYTES:
        raise Blocked(f"{url} is {size} bytes, over the {MAX_MODEL_BYTES} limit")
    blob = deps.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    files = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
        for member in tar.getmembers():
            name = member.name.removeprefix("./")
            if not member.isreg() or "/" in name or not APP_FILE.match(name):
                continue                      # training extras (weights.pth, PNGs, splits.json, ...)
            if name in files:
                raise Blocked(f"{name} appears twice in {url}")
            files[name] = tar.extractfile(member).read()
    if not any(n.endswith(".onnx") for n in files):
        raise Blocked(f"no .onnx file at the top level of {url}")
    return files


def _spec(files: dict) -> tuple:
    names = [n for n in files if n.endswith("_spec.json")]
    if len(names) != 1:
        raise Blocked(f"expected one *_spec.json, found {names}")
    try:
        spec = json.loads(files[names[0]])
    except ValueError:
        raise Blocked(f"{names[0]} is not valid JSON") from None
    if not isinstance(spec, dict):
        raise Blocked(f"{names[0]} is not a JSON object")
    return names[0], spec


def _live(deps: Deps, modality: str) -> tuple:
    """(version, spec) of the model phones get today, or (None, None) if nothing is published."""
    try:
        pointer = json.loads(deps.s3.get_object(Bucket=deps.artifacts_bucket,
                                                Key=f"models/{modality}/current.json")["Body"].read())
    except ClientError as err:
        if err.response["Error"]["Code"] in _MISSING:
            return None, None
        raise
    key = f"models/{modality}/{pointer['version']}/{pointer['bundle']}"
    blob = deps.s3.get_object(Bucket=deps.artifacts_bucket, Key=key)["Body"].read()
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:bz2") as tar:
        for member in tar.getmembers():
            if member.isreg() and member.name.removeprefix("./").endswith("_spec.json"):
                return pointer["version"], json.loads(tar.extractfile(member).read())
    raise Blocked(f"live bundle {key} has no *_spec.json")


def _next_version(deps: Deps, modality: str, now: dt.datetime) -> str:
    """Same rule as scripts/publish-model.sh: YYYY-MM-DD, then YYYY-MM-DD.2, .3, ..."""
    base = now.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")
    version, rev = base, 1
    while _exists(deps, f"models/{modality}/{version}/publish.json"):
        rev += 1
        version = f"{base}.{rev}"
    return version


def _exists(deps: Deps, key: str) -> bool:
    try:
        deps.s3.head_object(Bucket=deps.artifacts_bucket, Key=key)
        return True
    except ClientError as err:
        if err.response["Error"]["Code"] in _MISSING:
            return False
        raise


def _bundle(files: dict) -> bytes:
    """Flat tar.bz2 with sorted names, the format the app's installer expects."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2", format=tarfile.GNU_FORMAT) as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size = len(files[name])
            info.mode = 0o644
            info.mtime = 0
            tar.addfile(info, io.BytesIO(files[name]))
    return out.getvalue()


def _notify(deps: Deps, subject: str, message: str) -> None:
    if not deps.topic_arn:
        return
    try:
        deps.sns.publish(TopicArn=deps.topic_arn, Subject=subject[:100], Message=message)
    except ClientError:
        log.exception("could not send notification %r", subject)
