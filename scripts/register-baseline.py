#!/usr/bin/env python3
"""Register the app's live baseline-1 model of each modality as an Approved SageMaker model package.

This makes baseline-1 the first champion that every trained model is compared against
(docs/architecture.md §6.4, §14). Run it once per modality; re-running is safe.

For each modality it:
  1. reads s3://<artifacts>/models/<modality>/current.json (the app's live pointer) and downloads the
     bundle it names, checking size and sha256;
  2. checks the bundle holds exactly the files current.json lists, all plain files at the top level,
     and that the spec's release_version is the one being registered;
  3. repackages those files as a reproducible model.tar.gz (same bytes on every run) and uploads it to
     s3://<artifacts>/models/baseline/<modality>/<release>/model.tar.gz, unless it is already there
     with the same sha256 (a different file there is an error: nothing is overwritten);
  4. creates a model package in ai-for-life-dev-<modality>, status Approved, pointing at that file,
     unless the group already has a package for this release_version.

Usage (repo root, developer credentials; DataUploader cannot create model packages):
  python scripts/register-baseline.py --dry-run                  # everything except steps 3-4's writes
  python scripts/register-baseline.py --modality lung            # one modality for real
  python scripts/register-baseline.py                            # all four
Credentials: AWS_PROFILE or --profile. Region must be us-east-2. boto3 cannot read `aws login`
sessions without botocore[crt], so use a credential_process profile such as group-tf
(`AWS_PROFILE=group-tf python scripts/register-baseline.py --dry-run`).

Only model files (no patient data) are downloaded, and only into memory.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile

import boto3
from botocore.exceptions import BotoCoreError, ClientError

REGION = "us-east-2"
MODALITIES = ("heart", "lung", "ear", "skin")
PROJECT = "ai-for-life-dev"
MAX_BUNDLE_BYTES = 200 * 1024 * 1024
# CustomerMetadataProperties keys and values: 1-256 of letters, digits, spaces and _.:/=+-@
META_VALUE = re.compile(r"[\w\s.:/=+\-@]{1,256}")
# Recorded on the package so it could be deployed later; nothing is deployed by this script.
# Newest PyTorch inference image in sagemaker-python-sdk image_uri_config/pytorch.json for us-east-2.
DEFAULT_IMAGE = "763104351884.dkr.ecr.us-east-2.amazonaws.com/pytorch-inference:2.6.0-cpu-py312"


class Fail(Exception):
    """A check failed for one modality; the others still run."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_state() -> tuple[str, bool]:
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, check=True).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return "unknown", True


def read_bundle(blob: bytes, expected_files: list[str]) -> dict[str, bytes]:
    """Read a .tar.bz2 bundle into memory. Only flat, regular files listed in current.json are allowed."""
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:bz2") as tar:
        for member in tar.getmembers():
            name = member.name
            if not member.isreg():
                raise Fail(f"bundle member {name!r} is not a regular file")
            if "/" in name or "\\" in name or name in ("", ".", ".."):
                raise Fail(f"bundle member {name!r} is not a top-level file name")
            if name in files:
                raise Fail(f"bundle member {name!r} appears twice")
            handle = tar.extractfile(member)
            if handle is None:
                raise Fail(f"cannot read bundle member {name!r}")
            files[name] = handle.read()
    if sorted(files) != sorted(expected_files):
        raise Fail(f"bundle holds {sorted(files)}, current.json lists {sorted(expected_files)}")
    return files


def build_model_tar(files: dict[str, bytes]) -> bytes:
    """Reproducible model.tar.gz: sorted names, fixed times, owners and modes."""
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tar:
            for name in sorted(files):
                info = tarfile.TarInfo(name)
                info.size = len(files[name])
                info.mtime = 0
                info.mode = 0o644
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                tar.addfile(info, io.BytesIO(files[name]))
    return raw.getvalue()


def find_existing_package(sm, group: str, release: str) -> str | None:
    """ARN of a package in the group already registered for this release_version, if any."""
    paginator = sm.get_paginator("list_model_packages")
    for page in paginator.paginate(ModelPackageGroupName=group):
        for summary in page["ModelPackageSummaryList"]:
            arn = summary["ModelPackageArn"]
            props = sm.describe_model_package(ModelPackageName=arn).get("CustomerMetadataProperties", {})
            if props.get("release_version") == release:
                return arn
    return None


def register(modality: str, args, s3, sm, bucket: str, caller: str, git_sha: str, git_dirty: bool) -> str:
    group = f"{PROJECT}-{modality}"
    try:
        sm.describe_model_package_group(ModelPackageGroupName=group)
    except ClientError as err:
        raise Fail(f"model package group {group} not found: {err}") from err

    existing = find_existing_package(sm, group, args.release_version)
    if existing:
        return f"[SKIP] {modality}: {group} already has {args.release_version}: {existing}"

    # 1. The live pointer and its bundle.
    pointer_key = f"models/{modality}/current.json"
    pointer = json.loads(s3.get_object(Bucket=bucket, Key=pointer_key)["Body"].read())
    if pointer.get("modality") != modality:
        raise Fail(f"{pointer_key} says modality {pointer.get('modality')!r}")
    bundle_key = f"models/{modality}/{pointer['version']}/{pointer['bundle']}"
    size = s3.head_object(Bucket=bucket, Key=bundle_key)["ContentLength"]
    if size > MAX_BUNDLE_BYTES:
        raise Fail(f"{bundle_key} is {size} bytes, over the {MAX_BUNDLE_BYTES} limit")
    blob = s3.get_object(Bucket=bucket, Key=bundle_key)["Body"].read()
    if len(blob) != pointer["sizeBytes"] or sha256(blob) != pointer["sha256"]:
        raise Fail(f"{bundle_key} does not match current.json (size {len(blob)}, sha256 {sha256(blob)})")

    # 2. Contents and spec.
    files = read_bundle(blob, pointer["files"])
    spec_names = [n for n in files if n.endswith("_spec.json")]
    if len(spec_names) != 1:
        raise Fail(f"expected one *_spec.json in the bundle, found {spec_names}")
    spec = json.loads(files[spec_names[0]])
    if spec.get("release_version") != args.release_version:
        raise Fail(
            f"live model is release_version {spec.get('release_version')!r}, not {args.release_version!r}; "
            "the app has moved on, so this is not the baseline"
        )

    # 3. model.tar.gz in models/baseline/.
    model_tar = build_model_tar(files)
    model_sha = sha256(model_tar)
    model_key = f"models/baseline/{modality}/{args.release_version}/model.tar.gz"
    model_url = f"s3://{bucket}/{model_key}"
    try:
        head = s3.head_object(Bucket=bucket, Key=model_key)
        present_sha = head.get("Metadata", {}).get("sha256")
        if present_sha != model_sha:
            raise Fail(f"{model_url} exists with sha256 {present_sha}, expected {model_sha}; not overwriting")
        upload = "already uploaded"
    except ClientError as err:
        if err.response["Error"]["Code"] not in ("404", "NoSuchKey", "NotFound"):
            raise
        upload = "upload"

    # 4. The model package request.
    props = {
        "release_version": args.release_version,
        "modality": modality,
        "stage": "current",  # shadow-release design: stage = shadow | current | retired
        "source": "app",
        "source_bundle": f"s3://{bucket}/{bundle_key}",
        "source_bundle_sha256": pointer["sha256"],
        "source_version": str(pointer["version"]),
        "spec_version": str(spec.get("version", pointer.get("specVersion", ""))),
        "model_tar_sha256": model_sha,
        "files": " ".join(sorted(files)),
        "trained_by": "unknown-pre-pipeline",
        "registered_by": caller,
        "registered_with": "scripts/register-baseline.py",
        "git_sha": git_sha + ("-dirty" if git_dirty else ""),
    }
    for key, value in props.items():
        if not META_VALUE.fullmatch(key) or not META_VALUE.fullmatch(value):
            raise Fail(f"metadata {key}={value!r} breaks SageMaker's rules (1-256 chars, letters digits space _.:/=+-@)")
    request = {
        "ModelPackageGroupName": group,
        "ModelPackageDescription": (
            f"{modality} {args.release_version}: the model live in the app (models/{modality}/current.json, "
            f"version {pointer['version']}). Registered as the first champion; not trained by this pipeline."
        ),
        "ModelApprovalStatus": "Approved",
        # Same model bytes -> same token, so a retried call cannot create a second package.
        "ClientToken": model_sha[:32],
        "InferenceSpecification": {
            "Containers": [{"Image": args.image_uri, "ModelDataUrl": model_url}],
            "SupportedContentTypes": ["application/json"],
            "SupportedResponseMIMETypes": ["application/json"],
        },
        "CustomerMetadataProperties": props,
    }

    summary = (
        f"{modality}: bundle {bundle_key} ({len(blob):,} B, sha256 ok), files {sorted(files)}, "
        f"spec {spec_names[0]} release_version={spec['release_version']}\n"
        f"       model.tar.gz {len(model_tar):,} B sha256 {model_sha} -> {model_url} ({upload})"
    )
    if args.dry_run:
        return f"[DRY ] {summary}\n       would create in {group}:\n" + json.dumps(request, indent=2)

    if upload == "upload":
        s3.put_object(
            Bucket=bucket,
            Key=model_key,
            Body=model_tar,
            ContentType="application/gzip",
            Metadata={"sha256": model_sha, "source-bundle-sha256": pointer["sha256"]},
            IfNoneMatch="*",  # never replace an object that appeared meanwhile
        )
    arn = sm.create_model_package(**request)["ModelPackageArn"]
    # CreateModelPackage has no ApprovalDescription; it is set with an update.
    sm.update_model_package(
        ModelPackageArn=arn,
        ModelApprovalStatus="Approved",
        ApprovalDescription=f"Already live in the app as {args.release_version} since {pointer['version']}.",
    )
    return f"[DONE] {summary}\n       registered {arn} (Approved)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--modality", action="append", choices=MODALITIES, help="repeatable; default: all four")
    parser.add_argument("--dry-run", action="store_true", help="read and check everything, write nothing")
    parser.add_argument("--release-version", default="baseline-1")
    parser.add_argument("--image-uri", default=DEFAULT_IMAGE)
    parser.add_argument("--bucket", help="artifacts bucket (default: ai-for-life-dev-artifacts-<account>)")
    parser.add_argument("--profile", help="AWS profile (default: AWS_PROFILE)")
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    if session.region_name != REGION:
        print(f"ERROR: region is {session.region_name}; the group account only allows {REGION}.", file=sys.stderr)
        return 1
    identity = session.client("sts").get_caller_identity()
    bucket = args.bucket or f"{PROJECT}-artifacts-{identity['Account']}"
    s3, sm = session.client("s3"), session.client("sagemaker")
    git_sha, git_dirty = git_state()

    print(f"==> Register {args.release_version}{' (DRY RUN: nothing is written)' if args.dry_run else ''}")
    print(f"    Caller : {identity['Arn']}")
    print(f"    Bucket : s3://{bucket}/")
    print(f"    Image  : {args.image_uri}")
    print(f"    Commit : {git_sha}{' (dirty)' if git_dirty else ''}\n")

    failed = 0
    for modality in args.modality or MODALITIES:
        try:
            print(register(modality, args, s3, sm, bucket, identity["Arn"], git_sha, git_dirty) + "\n")
        except (Fail, ClientError, BotoCoreError, KeyError, ValueError, tarfile.TarError) as err:
            failed += 1
            print(f"[FAIL] {modality}: {err}\n", file=sys.stderr)
    print(f"==> {'Dry run done' if args.dry_run else 'Done'}: {len(args.modality or MODALITIES) - failed} ok, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
