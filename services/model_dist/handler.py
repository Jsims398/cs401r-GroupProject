"""POST /models/{modality}/latest — tells the app which model bundle to download.

Reads the publish pointer for one slot and returns it with a short-lived presigned GET
for the bundle. Two slots exist: "current" (`models/<modality>/current.json`, written by
scripts/publish-model.sh) and "shadow" (`models/<modality>/shadow.json`, the model under
trial). The request body is `{}` / empty (current) or `{"slot": "current"|"shadow"}`. The app verifies `sha256` before extracting and compares `publishedAt` to decide
whether the download is newer than what it already has.

Contract: cs401r-android-app/docs/api/model-distribution-api.md
"""
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from shadow_trials.labels import MODALITIES

log = logging.getLogger()
log.setLevel(logging.INFO)

DEFAULT_PRESIGN_EXPIRY_S = 900
_MISSING = ("404", "NoSuchKey", "NotFound")
SLOTS = ("current", "shadow")
_REQUIRED = ("version", "publishedAt", "sha256", "sizeBytes", "bundle", "files")


class BadRequest(Exception):
    """HTTP 400; the message is safe to return to the client."""


class NotFound(Exception):
    """HTTP 404: no model is published in this slot for this modality."""


@dataclass
class Deps:
    s3: Any
    bucket: str
    presign_expiry_s: int = DEFAULT_PRESIGN_EXPIRY_S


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
        presign_expiry_s=int(os.environ.get("PRESIGN_EXPIRY_S", DEFAULT_PRESIGN_EXPIRY_S)),
    )


_deps: Deps | None = None


def pointer_key(modality: str, slot: str) -> str:
    """S3 key of the publish pointer for one slot of one modality."""
    return f"models/{modality}/{slot}.json"


def _slot(event: dict) -> str:
    """The requested slot from the proxy event body (string or None); default "current"."""
    raw = event.get("body")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return "current"
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        raise BadRequest("body must be a JSON object") from None
    if not isinstance(value, dict):
        raise BadRequest("body must be a JSON object")
    slot = value.get("slot", "current")
    if slot not in SLOTS:  # also rejects non-strings such as 5
        raise BadRequest(f"slot must be one of {list(SLOTS)}")
    return slot


def handler(event: dict, context, deps: Deps | None = None) -> dict:
    global _deps
    if deps is None:
        _deps = _deps or default_deps()
        deps = _deps
    route = event.get("resource")
    modality = (event.get("pathParameters") or {}).get("modality")
    if (event.get("httpMethod") or "POST") != "POST":
        return _response(405, {"error": "method not allowed"})
    try:
        if route != "/models/{modality}/latest":
            raise NotFound("unknown route")
        manifest = latest(modality, deps, _slot(event))
        return _response(200, manifest)
    except BadRequest as e:
        return _response(400, {"error": str(e)})
    except NotFound as e:
        return _response(404, {"error": str(e)})
    except Exception:
        log.exception("unhandled error route=%s modality=%s", route, modality)
        return _response(500, {"error": "internal error"})


def latest(modality: str | None, deps: Deps, slot: str = "current") -> dict:
    """The manifest for one modality and slot, with a presigned bundle URL."""
    if modality not in MODALITIES:
        raise BadRequest(f"modality must be one of {list(MODALITIES)}")
    if slot not in SLOTS:
        raise BadRequest(f"slot must be one of {list(SLOTS)}")
    key_ptr = pointer_key(modality, slot)
    missing_msg = (
        f"no current model published for {modality}"
        if slot == "current"
        else f"no shadow model running for {modality}"
    )
    # HEAD first, then GET. With only s3:GetObject, S3 answers a missing key with 403
    # instead of 404; the role has s3:ListBucket scoped to models/* so HEAD reports the
    # absence correctly (this is the same reason ingest_api's /complete probes with HEAD).
    # A plain GET does not honour that s3:prefix condition, which is why the probe is HEAD.
    try:
        deps.s3.head_object(Bucket=deps.bucket, Key=key_ptr)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in _MISSING:
            raise NotFound(missing_msg) from None
        raise
    try:
        raw = deps.s3.get_object(Bucket=deps.bucket, Key=key_ptr)["Body"].read()
    except ClientError as e:
        # Deleted between the HEAD and the GET: still a "nothing published" answer.
        if e.response.get("Error", {}).get("Code") in _MISSING:
            raise NotFound(missing_msg) from None
        raise
    pointer = _pointer(raw, key_ptr)

    key = f"models/{modality}/{pointer['version']}/{pointer['bundle']}"
    url = deps.s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": deps.bucket, "Key": key},
        ExpiresIn=deps.presign_expiry_s,
    )
    return {
        "modality": modality,
        "slot": slot,
        "version": pointer["version"],
        "publishedAt": pointer["publishedAt"],
        "specVersion": pointer["specVersion"],
        "sizeBytes": pointer["sizeBytes"],
        "sha256": pointer["sha256"],
        "url": url,
        "expiresAt": int(time.time() * 1000) + deps.presign_expiry_s * 1000,
        "files": pointer["files"],
    }


def _pointer(raw: bytes, name: str) -> dict:
    """Parse and sanity-check the publish pointer; a bad pointer is a server fault."""
    try:
        value = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"{name} is not valid JSON") from None
    if not isinstance(value, dict):
        raise RuntimeError(f"{name} must be a JSON object")
    missing = [k for k in _REQUIRED if k not in value]
    if missing:
        raise RuntimeError(f"{name} is missing {missing}")
    if not isinstance(value["files"], list) or not value["files"]:
        raise RuntimeError(f"{name} needs a non-empty files list")
    # The bundle is a single file name: no path segments, so it cannot escape the prefix.
    if not isinstance(value["bundle"], str) or "/" in value["bundle"] or ".." in value["bundle"]:
        raise RuntimeError(f"{name} bundle must be a bare file name")
    return value


def _response(status: int, body: dict) -> dict:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }
