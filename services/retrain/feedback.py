"""Clinician-labelled app exams -> versioned training snapshots.

Design: docs/architecture.md §4.6 and §15. Everything here works on S3 only, inside AWS: exam data
never reaches a laptop.

Where the data is (written by services/ingest):
  app-uploads/raw/<modality>/<examId>/       the exam: input file(s), metadata.json, _complete
  app-uploads/labeled/<modality>/<examId>/label.json   the clinician's label (services/ingest/labels.py)

A snapshot is a full, immutable copy of every usable labelled exam at one moment:
  datasets/<modality>/app_feedback/<YYYYMMDDTHHMMSSZ>/<examId>/{input files, metadata.json, label.json}
                                                     labels.csv, _source.json, _manifest.json (last)
  datasets/<modality>/app_feedback/<name>.started.json   written after a training run was started on it

The manifest uses the same hash rule as ml/datasets/manifest.py (tests check they agree), so the
pipeline's Prepare step verifies a snapshot exactly like a public dataset.
"""
import csv
import datetime as dt
import hashlib
import io
import json
import re
from dataclasses import dataclass

from shadow_trials.labels import ALLOWED, NOT_LISTED

LABELED_PREFIX = "app-uploads/labeled/"
RAW_PREFIX = "app-uploads/raw/"
LABEL_FILE = "label.json"
COMPLETE_MARKER = "_complete"
METADATA_FILE = "metadata.json"
MANIFEST_NAME = "_manifest.json"
SOURCE_NAME = "_source.json"
STARTED_SUFFIX = ".started.json"
EXCLUDED = {MANIFEST_NAME, SOURCE_NAME}          # same as ml/datasets/manifest.py
MANIFEST_VERSION = 1
HOLDOUT_EVERY = 5                                # 1 exam in 5 is kept out of training (field test)
SNAPSHOT_NAME = re.compile(r"^\d{8}T\d{6}Z$")
_EXAM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")


@dataclass(frozen=True)
class Case:
    exam_id: str
    truth_label: str
    truth_source: str
    reviewer_id: str
    labeled_at_ms: int
    model_version: str
    current_label: str
    shadow_version: str
    shadow_label: str
    label_key: str

    @property
    def split(self) -> str:
        return split_for(self.exam_id)


def split_for(exam_id: str) -> str:
    """Fixed by the exam ID, so an exam keeps its split in every snapshot."""
    bucket = int(hashlib.sha256(exam_id.encode("utf-8")).hexdigest()[:8], 16) % HOLDOUT_EVERY
    return "field_test" if bucket == 0 else "train"


def dataset_hash(entries) -> str:
    """entries: iterable of (relative_posix_path, sha256). Same rule as ml/datasets/manifest.py."""
    lines = sorted(f"{path} {sha}" for path, sha in entries)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def parse_label(modality: str, key: str, raw: bytes, sources: frozenset) -> tuple:
    """Returns (Case, None) for a usable label, else (None, reason)."""
    try:
        label = json.loads(raw)
    except ValueError:
        return None, "bad_json"
    if not isinstance(label, dict):
        return None, "bad_json"
    exam_id = str(label.get("examId", ""))
    if not _EXAM_ID.match(exam_id) or key != f"{LABELED_PREFIX}{modality}/{exam_id}/{LABEL_FILE}":
        return None, "bad_exam_id"
    if label.get("modality") != modality:
        return None, "wrong_modality"
    if label.get("truthSource") not in sources:
        return None, "source_not_counted"
    truth = label.get("truthLabel")
    if truth == NOT_LISTED:
        return None, "not_listed"
    if truth not in ALLOWED.get(modality, ()):
        return None, "unknown_label"
    current = label.get("current") or {}
    shadow = label.get("shadow") or {}
    return Case(
        exam_id=exam_id,
        truth_label=truth,
        truth_source=label["truthSource"],
        reviewer_id=str(label.get("reviewerId", "")),
        labeled_at_ms=int(label.get("labeledAtMs") or 0),
        model_version=str(label.get("modelVersion") or ""),
        current_label=str(current.get("label") or "") if isinstance(current, dict) else "",
        shadow_version=str(label.get("shadowModelVersion") or ""),
        shadow_label=str(shadow.get("label") or "") if isinstance(shadow, dict) else "",
        label_key=key,
    ), None


def list_keys(s3, bucket: str, prefix: str):
    """(key, size) for every object under prefix."""
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            yield obj["Key"], obj["Size"]


def raw_exams(s3, bucket: str, modality: str) -> dict:
    """examId -> sorted input keys, for complete exams only (has _complete and an input file)."""
    prefix = f"{RAW_PREFIX}{modality}/"
    found: dict[str, list] = {}
    for key, _ in list_keys(s3, bucket, prefix):
        rest = key[len(prefix):]
        exam_id, _, name = rest.partition("/")
        if not name or "/" in name:
            continue
        found.setdefault(exam_id, []).append(name)
    exams = {}
    for exam_id, names in found.items():
        inputs = sorted(n for n in names if n not in (COMPLETE_MARKER, METADATA_FILE))
        if COMPLETE_MARKER in names and inputs and _EXAM_ID.match(exam_id):
            keep = inputs + ([METADATA_FILE] if METADATA_FILE in names else [])
            exams[exam_id] = [f"{prefix}{exam_id}/{n}" for n in keep]
    return exams


def usable_cases(s3, bucket: str, modality: str, sources: frozenset) -> tuple:
    """(cases by examId, raw keys by examId, counts of skipped labels by reason)."""
    raw = raw_exams(s3, bucket, modality)
    cases, skipped = {}, {}
    for key, _ in list_keys(s3, bucket, f"{LABELED_PREFIX}{modality}/"):
        if not key.endswith("/" + LABEL_FILE):
            continue
        case, reason = parse_label(modality, key, s3.get_object(Bucket=bucket, Key=key)["Body"].read(), sources)
        if case and case.exam_id not in raw:
            case, reason = None, "exam_incomplete"
        if case:
            cases[case.exam_id] = case
        else:
            skipped[reason] = skipped.get(reason, 0) + 1
    return cases, raw, skipped


def snapshot_root(modality: str) -> str:
    return f"datasets/{modality}/app_feedback/"


def last_started_snapshot(s3, bucket: str, modality: str):
    """(name, set of examIds) of the newest snapshot a training run was started on, or (None, set())."""
    root = snapshot_root(modality)
    started = sorted(
        key[len(root):-len(STARTED_SUFFIX)]
        for key, _ in list_keys(s3, bucket, root)
        if key.endswith(STARTED_SUFFIX) and "/" not in key[len(root):]
    )
    for name in reversed(started):
        if not SNAPSHOT_NAME.match(name):
            continue
        source = json.loads(s3.get_object(Bucket=bucket, Key=f"{root}{name}/{SOURCE_NAME}")["Body"].read())
        return name, {c["examId"] for c in source.get("cases", [])}
    return None, set()


def snapshot_name(now: dt.datetime) -> str:
    return now.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_snapshot(s3, bucket: str, modality: str, cases: dict, raw: dict, name: str,
                   skipped: dict, created_by: str, now: dt.datetime) -> dict:
    """Copies every case into a new snapshot folder and writes its manifest last. Returns the manifest."""
    if not SNAPSHOT_NAME.match(name):
        raise ValueError(f"bad snapshot name {name!r}")
    root = f"{snapshot_root(modality)}{name}/"
    files = []

    def put(rel: str, body: bytes, content_type: str = "application/octet-stream"):
        s3.put_object(Bucket=bucket, Key=root + rel, Body=body, ContentType=content_type)
        files.append({"path": rel, "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)})

    rows = []
    for exam_id in sorted(cases):
        case = cases[exam_id]
        inputs = []
        for key in raw[exam_id]:
            file_name = key.rsplit("/", 1)[1]
            put(f"{exam_id}/{file_name}", s3.get_object(Bucket=bucket, Key=key)["Body"].read())
            if file_name != METADATA_FILE:
                inputs.append(file_name)
        put(f"{exam_id}/{LABEL_FILE}", s3.get_object(Bucket=bucket, Key=case.label_key)["Body"].read(),
            "application/json")
        rows.append([exam_id, case.split, case.truth_label, case.truth_source, case.reviewer_id,
                     case.labeled_at_ms, " ".join(inputs), case.model_version, case.current_label,
                     case.shadow_version, case.shadow_label])

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["exam_id", "split", "truth_label", "truth_source", "reviewer_id", "labeled_at_ms",
                     "input_files", "model_version", "current_label", "shadow_model_version", "shadow_label"])
    writer.writerows(rows)
    put("labels.csv", out.getvalue().encode("utf-8"), "text/csv")

    when = now.astimezone(dt.timezone.utc).isoformat(timespec="seconds")
    source = {
        "source": f"app_feedback/{name}",
        "modality": modality,
        "origin": f"s3://{bucket}/{LABELED_PREFIX}{modality}/ + s3://{bucket}/{RAW_PREFIX}{modality}/",
        "license": "clinical data collected by the app; stays in this bucket",
        "retrieved_at": when,
        "tls_verified": True,
        "skipped_labels": skipped,
        "splits": {s: sum(1 for c in cases.values() if c.split == s) for s in ("train", "field_test")},
        "cases": [{"examId": c.exam_id, "split": c.split, "truthLabel": c.truth_label,
                   "truthSource": c.truth_source} for c in sorted(cases.values(), key=lambda c: c.exam_id)],
    }
    s3.put_object(Bucket=bucket, Key=root + SOURCE_NAME, Body=json.dumps(source, indent=1).encode(),
                  ContentType="application/json")

    files.sort(key=lambda f: f["path"])
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "source": source["source"],
        "modality": modality,
        "origin": source["origin"],
        "license": source["license"],
        "retrieved_at": when,
        "tls_verified": True,
        "archives": [],
        "uploaded_by": created_by,
        "uploaded_at": when,
        "file_count": len(files),
        "total_bytes": sum(f["bytes"] for f in files),
        "files_sha256": dataset_hash((f["path"], f["sha256"]) for f in files),
        "hash_rule": "sha256 of sorted '<path> <sha256>' lines, excluding _manifest.json, _source.json "
                     "and *.npz, *.part",
        "files": files,
    }
    s3.put_object(Bucket=bucket, Key=root + MANIFEST_NAME, Body=(json.dumps(manifest, indent=1) + "\n").encode(),
                  ContentType="application/json")
    return manifest


def mark_started(s3, bucket: str, modality: str, name: str, record: dict) -> None:
    s3.put_object(Bucket=bucket, Key=f"{snapshot_root(modality)}{name}{STARTED_SUFFIX}",
                  Body=json.dumps(record, indent=1).encode(), ContentType="application/json")
