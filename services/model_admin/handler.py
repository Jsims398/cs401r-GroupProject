"""Model admin Lambda: an ML engineer invokes it by hand to change which model phones download.

Event: {"action": "publish_shadow" | "promote" | "retire", "modality": str, "version": str}
  publish_shadow  point the shadow slot at an already-published version; older shadow trials are superseded
  promote         the running shadow becomes the current model; its trials close as "promoted"
  retire          the running shadow is removed; its trials close as "retired"

There is no API route. Any refusal raises ValueError with a plain message, before the first write.
"""
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from common.versions import RELEASE_RULE, VERSION_RULE, is_release_version, is_valid_version
from model_dist.handler import SLOTS, pointer_key
from shadow_trials.admin import close_shadow_trials, supersede_other_shadows, tombstone_shadow
from shadow_trials.labels import MODALITIES
from shadow_trials.store import closed_key

log = logging.getLogger()
log.setLevel(logging.INFO)

ACTIONS = ("publish_shadow", "promote", "retire")
_MISSING = ("404", "NoSuchKey", "NotFound")
# Same field set as write_pointer in scripts/publish-model.sh.
_POINTER_FIELDS = ("specVersion", "sizeBytes", "sha256", "bundle", "files")
CURRENT, SHADOW = SLOTS


@dataclass
class Deps:
    s3: Any
    bucket: str
    trials: Any  # DynamoDB Table
    now_ms: Callable[[], int]


def default_deps() -> Deps:
    region = os.environ.get("AWS_REGION", "us-east-2")
    endpoint = os.environ.get("S3_ENDPOINT_URL") or f"https://s3.{region}.amazonaws.com"
    s3 = boto3.client(
        "s3",
        region_name=region,
        endpoint_url=endpoint,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )
    return Deps(
        s3=s3,
        bucket=os.environ["ARTIFACTS_BUCKET"],
        trials=boto3.resource("dynamodb", region_name=region).Table(os.environ["TRIALS_TABLE"]),
        now_ms=lambda: int(time.time() * 1000),
    )


_deps: Deps | None = None


def handler(event: dict, context, deps: Deps | None = None) -> dict:
    global _deps
    action, modality, version = _validate(event)
    if deps is None:
        _deps = _deps or default_deps()
        deps = _deps
    if action == "publish_shadow":
        published_at, trials = _publish_shadow(deps, modality, version)
    elif action == "promote":
        published_at, trials = _promote(deps, modality, version)
    else:
        published_at, trials = _retire(deps, modality, version)
    log.info(json.dumps({"action": action, "modality": modality, "version": version, "trials": trials}))
    return {"ok": True, "action": action, "modality": modality, "version": version,
            "publishedAt": published_at, "trials": trials}


def _validate(event: dict) -> tuple[str, str, str]:
    action, modality, version = event.get("action"), event.get("modality"), event.get("version")
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {list(ACTIONS)}")
    if modality not in MODALITIES:
        raise ValueError(f"modality must be one of {list(MODALITIES)}")
    if not isinstance(version, str) or not version:
        raise ValueError("version is required")
    if not is_valid_version(version):
        raise ValueError(f"version must be {VERSION_RULE}")
    return action, modality, version


def _read_json(deps: Deps, key: str) -> dict | None:
    """The JSON object stored at key, or None when the key does not exist."""
    try:
        raw = deps.s3.get_object(Bucket=deps.bucket, Key=key)["Body"].read()
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in _MISSING:
            return None
        raise
    return json.loads(raw)


def _write_pointer(deps: Deps, modality: str, slot: str, version: str, record: dict, published_at: int) -> dict:
    pointer = {"modality": modality, "version": version, "publishedAt": published_at,
               **{k: record[k] for k in _POINTER_FIELDS}}
    deps.s3.put_object(Bucket=deps.bucket, Key=pointer_key(modality, slot),
                       Body=json.dumps(pointer, indent=2).encode(), ContentType="application/json")
    return pointer


def _publish_shadow(deps: Deps, modality: str, version: str) -> tuple[int, list[str]]:
    if not is_release_version(version):
        # Phones refuse any other format, so the shadow would never reach them.
        raise ValueError(f"shadow version must be {RELEASE_RULE}; got {version}")
    record = _read_json(deps, f"models/{modality}/{version}/publish.json")
    if record is None:
        raise ValueError(f"{modality} {version} is not published; run publish-model.sh first")
    current = _read_json(deps, pointer_key(modality, CURRENT))
    if current is not None and current.get("specVersion") != record["specVersion"]:
        raise ValueError(
            f"specVersion mismatch: current is {current.get('specVersion')}, "
            f"{version} is {record['specVersion']}; nothing changed"
        )
    if current is not None and version == current.get("version"):
        raise ValueError(f"{version} is identical to the current model (same version); nothing changed")
    if current is not None and record["sha256"] == current.get("sha256"):
        raise ValueError(f"{version} is identical to the current model (same sha256); nothing changed")
    closed = deps.trials.get_item(Key={"modality": modality, "pair": closed_key(version)}).get("Item")
    if closed is not None:
        # Labels for a closed shadow never count, so its trial could never decide.
        raise ValueError(f"{version} was already {closed.get('status')}; publish it under a new version")
    replaced = _read_json(deps, pointer_key(modality, SHADOW))
    published_at = deps.now_ms()
    _write_pointer(deps, modality, SHADOW, version, record, published_at)
    if replaced is not None and replaced.get("version") not in (None, version):
        # The old shadow may have no trial rows yet; its late labels must not open one.
        tombstone_shadow(deps.trials, modality, replaced["version"], "superseded")
    return published_at, supersede_other_shadows(deps.trials, modality, version)


def _running_shadow(deps: Deps, modality: str, version: str) -> dict:
    shadow = _read_json(deps, pointer_key(modality, SHADOW))
    if shadow is None:
        raise ValueError(f"no shadow running for {modality}")
    if shadow.get("version") != version:
        raise ValueError(f"shadow is {shadow.get('version')}, not {version}; nothing changed")
    return shadow


def _promote(deps: Deps, modality: str, version: str) -> tuple[int, list[str]]:
    shadow = _running_shadow(deps, modality, version)
    published_at = deps.now_ms()
    # current.json first, then delete shadow.json: a crash in between is safe to re-run.
    _write_pointer(deps, modality, CURRENT, version, shadow, published_at)
    deps.s3.delete_object(Bucket=deps.bucket, Key=pointer_key(modality, SHADOW))
    return published_at, close_shadow_trials(deps.trials, modality, version, "promoted")


def _retire(deps: Deps, modality: str, version: str) -> tuple[None, list[str]]:
    _running_shadow(deps, modality, version)
    deps.s3.delete_object(Bucket=deps.bucket, Key=pointer_key(modality, SHADOW))
    return None, close_shadow_trials(deps.trials, modality, version, "retired")
