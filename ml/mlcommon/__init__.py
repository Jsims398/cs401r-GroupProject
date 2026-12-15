"""Helpers shared by the pipeline job scripts (prepare, train, evaluate, register).

Kept free of torch so the evaluation and registration code can be unit-tested without it.
"""
import json
import os
import sys
import time
from pathlib import Path

ML_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ML_ROOT / "contracts"
MODALITIES = ("heart", "lung", "ear", "skin")


def metric(name: str, value) -> None:
    """One line per metric; the pipeline's metric_definitions turn these into CloudWatch metrics."""
    print(f"metric: {name}={value}", flush=True)


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, default=_jsonable) + "\n", encoding="utf-8")


def _jsonable(value):
    try:
        import numpy as np
        if isinstance(value, np.generic):
            return value.item()
        if isinstance(value, np.ndarray):
            return value.tolist()
    except ImportError:
        pass
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def contract(modality: str) -> dict:
    return read_json(CONTRACTS / f"{modality}.json")


def parse_s3_uri(uri: str) -> tuple:
    if not uri.startswith("s3://"):
        raise ValueError(f"not an s3:// URI: {uri!r}")
    bucket, _, key = uri[5:].partition("/")
    return bucket, key


def download_prefix(s3, uri: str, dest) -> list:
    """Download every object under an s3:// prefix into dest, keeping relative paths."""
    bucket, prefix = parse_s3_uri(uri)
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    dest = Path(dest)
    got = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            rel = obj["Key"][len(prefix):]
            if not rel or rel.endswith("/") or ".." in Path(rel).parts:
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, obj["Key"], str(target))
            got.append(rel)
    return got


def git_sha() -> str:
    return os.environ.get("DXAI_GIT_SHA", "unknown")


# Where SageMaker looks for the failure reason: Training jobs read output/failure, Processing jobs
# read output/message. Writing only output/failure left the failed Register steps of 2026-12-10/11
# with "AlgorithmError: , exit code: 1" and no gate reasons, so both are written.
FAILURE_FILES = (Path("/opt/ml/output/failure"), Path("/opt/ml/output/message"))


def fail(message: str) -> None:
    """Exit non-zero with a message SageMaker shows as the step's failure reason."""
    for failure_file in FAILURE_FILES:
        if failure_file.parent.is_dir():  # only inside a SageMaker container; local runs use stderr
            failure_file.write_text(message[:1000], encoding="utf-8")
    print(f"FAILED: {message}", file=sys.stderr, flush=True)
    raise SystemExit(1)
