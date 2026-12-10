"""Glue job `<prefix>-curate`: raw JSON in S3 -> two Parquet tables for Athena (docs/architecture.md §16).

  app_labels         one row per clinician label (app-uploads/labeled/<m>/<examId>/label.json), joined
                     with its exam upload. Whether a label is usable for training, and if not why, comes
                     from the retrain trigger's own rules (services/retrain/feedback.parse_label), so this
                     table and the trigger always agree. Also: was the live model right, was the shadow
                     model right.
  model_evaluations  one row per pipeline evaluation (models/<m>/runs/<execution>/evaluation/evaluation.json):
                     candidate vs champion on the primary metric, its confidence interval, the gate.

Each table is partitioned by modality and fully rewritten on every run (a few thousand rows at most):
s3://<data bucket>/curated/<table>/modality=<m>/part-00000.parquet. Glue tables over these paths are
defined in Terraform with partition projection, so no crawler is needed.

Runs as a Glue Python shell job (Python 3.9, analytics library set for pyarrow), daily and on demand.
The services/ code (retrain, shadow_trials) is a zip in S3 (--SERVICES_ZIP) that the job puts on
sys.path itself: Python shell jobs do not load .zip files given in --extra-py-files. Locally, with
services/ on PYTHONPATH:

    python ml/glue/curate.py --DATA_BUCKET ... --ARTIFACTS_BUCKET ... --MODALITIES lung,heart,ear,skin \
        --COUNT_SOURCES confirmed,review [--dry-run]
"""
from __future__ import annotations

import datetime as dt
import io
import json
import sys

CURATED_PREFIX = "curated/"
PART = "part-00000.parquet"
ARGS = ("DATA_BUCKET", "ARTIFACTS_BUCKET", "MODALITIES", "COUNT_SOURCES", "SERVICES_ZIP")

# (column, type) per table; the Glue tables in modules/data_catalog list the same columns.
APP_LABEL_COLUMNS = [
    ("exam_id", "string"), ("truth_label", "string"), ("truth_source", "string"), ("reviewer_id", "string"),
    ("labeled_at", "timestamp"), ("model_version", "string"), ("current_label", "string"),
    ("shadow_model_version", "string"), ("shadow_label", "string"), ("usable", "boolean"),
    ("skip_reason", "string"), ("split", "string"), ("exam_complete", "boolean"), ("input_files", "int"),
    ("current_correct", "boolean"), ("shadow_correct", "boolean"), ("label_key", "string"),
    ("curated_at", "timestamp"),
]
EVALUATION_COLUMNS = [
    ("execution_id", "string"), ("evaluated_at", "timestamp"), ("quick", "boolean"),
    ("primary_metric", "string"), ("candidate_primary", "double"), ("champion_primary", "double"),
    ("diff", "double"), ("diff_ci_low", "double"), ("diff_ci_high", "double"), ("gate_passed", "boolean"),
    ("gate_reasons", "string"), ("parity_ok", "boolean"), ("parity_max_abs_diff", "double"),
    ("champion_version", "int"), ("champion_release", "string"), ("test_n", "int"),
    ("champion_test_overlap_possible", "boolean"), ("candidate_metrics", "string"),
    ("champion_metrics", "string"), ("data_sources", "string"), ("evaluation_key", "string"),
    ("curated_at", "timestamp"),
]


# ---------------------------------------------------------------- rows (pure, unit-tested)

def _ms_to_time(ms) -> dt.datetime | None:
    try:
        ms = int(ms)
    except (TypeError, ValueError):
        return None
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc).replace(tzinfo=None) if ms > 0 else None


def _correct(truth: str, predicted: str, usable: bool) -> bool | None:
    return (predicted == truth) if usable and predicted else None


def label_row(modality: str, key: str, raw: bytes, sources: frozenset, exams: dict, now: dt.datetime) -> dict:
    """One label.json -> one app_labels row. exams: examId -> input file names of complete exams."""
    from retrain import feedback

    case, reason = feedback.parse_label(modality, key, raw, sources)
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    exam_id = str(doc.get("examId", "") or key.rsplit("/", 2)[-2])
    if case and case.exam_id not in exams:
        case, reason = None, "exam_incomplete"           # the trigger's rule (feedback.usable_cases)
    current = doc.get("current") if isinstance(doc.get("current"), dict) else {}
    shadow = doc.get("shadow") if isinstance(doc.get("shadow"), dict) else {}
    truth = str(doc.get("truthLabel") or "")
    usable = case is not None
    return {
        "exam_id": exam_id,
        "truth_label": truth,
        "truth_source": str(doc.get("truthSource") or ""),
        "reviewer_id": str(doc.get("reviewerId") or ""),
        "labeled_at": _ms_to_time(doc.get("labeledAtMs")),
        "model_version": str(doc.get("modelVersion") or ""),
        "current_label": str(current.get("label") or ""),
        "shadow_model_version": str(doc.get("shadowModelVersion") or ""),
        "shadow_label": str(shadow.get("label") or ""),
        "usable": usable,
        "skip_reason": "" if usable else reason,
        "split": feedback.split_for(exam_id) if exam_id else "",
        "exam_complete": exam_id in exams,
        "input_files": len(exams.get(exam_id, ())),
        "current_correct": _correct(truth, str(current.get("label") or ""), usable),
        "shadow_correct": _correct(truth, str(shadow.get("label") or ""), usable),
        "label_key": key,
        "curated_at": now,
    }


def _num(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def evaluation_row(key: str, doc: dict, last_modified: dt.datetime, now: dt.datetime) -> dict:
    """One evaluation.json -> one model_evaluations row."""
    primary = doc.get("primary_metric") or ""
    candidate = (doc.get("candidate") or {}).get("metrics") or {}
    champion_doc = doc.get("champion") or {}
    champion = champion_doc.get("metrics") or {}
    boot = (doc.get("bootstrap") or {}).get(primary) or {}
    ci = boot.get("diff_ci95") or [None, None]
    gate = doc.get("gate") or {}
    parity = doc.get("parity") or {}
    version = champion_doc.get("version")
    # key: models/<m>/runs/<execution>/evaluation/evaluation.json
    execution = key.split("/")[3] if key.count("/") >= 5 else ""
    return {
        "execution_id": execution,
        "evaluated_at": last_modified.astimezone(dt.timezone.utc).replace(tzinfo=None)
        if last_modified.tzinfo else last_modified,
        "quick": bool(doc.get("quick")),
        "primary_metric": primary,
        "candidate_primary": _num(candidate.get(primary)),
        "champion_primary": _num(champion.get(primary)),
        "diff": _num(boot.get("diff")),
        "diff_ci_low": _num(ci[0]),
        "diff_ci_high": _num(ci[1]),
        "gate_passed": bool(gate.get("passed")),
        "gate_reasons": "; ".join(gate.get("reasons") or []),
        "parity_ok": parity.get("ok") if isinstance(parity.get("ok"), bool) else None,
        "parity_max_abs_diff": _num(parity.get("max_abs_diff")),
        "champion_version": int(version) if isinstance(version, int) else None,
        "champion_release": str(champion_doc.get("release_version") or ""),
        "test_n": int(candidate["n"]) if isinstance(candidate.get("n"), int) else None,
        "champion_test_overlap_possible": doc.get("champion_test_overlap_possible")
        if isinstance(doc.get("champion_test_overlap_possible"), bool) else None,
        "candidate_metrics": json.dumps(candidate, sort_keys=True),
        "champion_metrics": json.dumps(champion, sort_keys=True),
        "data_sources": json.dumps(doc.get("data_sources") or {}, sort_keys=True),
        "evaluation_key": key,
        "curated_at": now,
    }


# ---------------------------------------------------------------- S3 and Parquet

def _exams(s3, bucket: str, modality: str) -> dict:
    """examId -> input file names, complete exams only (the trigger's own rule)."""
    from retrain import feedback
    return {exam_id: [k.rsplit("/", 1)[1] for k in keys if not k.endswith("/" + feedback.METADATA_FILE)]
            for exam_id, keys in feedback.raw_exams(s3, bucket, modality).items()}


def app_label_rows(s3, bucket: str, modality: str, sources: frozenset, now: dt.datetime) -> list:
    from retrain import feedback
    exams = _exams(s3, bucket, modality)
    rows = []
    for key, _ in feedback.list_keys(s3, bucket, f"{feedback.LABELED_PREFIX}{modality}/"):
        if key.endswith("/" + feedback.LABEL_FILE):
            raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            rows.append(label_row(modality, key, raw, sources, exams, now))
    return rows


def evaluation_rows(s3, bucket: str, modality: str, now: dt.datetime) -> list:
    rows = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"models/{modality}/runs/"):
        for obj in page.get("Contents", []):
            if obj["Key"].endswith("/evaluation/evaluation.json"):
                doc = json.loads(s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read())
                rows.append(evaluation_row(obj["Key"], doc, obj["LastModified"], now))
    return rows


def to_parquet(rows: list, columns: list) -> bytes:
    import pyarrow as pa
    import pyarrow.parquet as pq
    types = {"string": pa.string(), "boolean": pa.bool_(), "int": pa.int32(), "double": pa.float64(),
             "timestamp": pa.timestamp("ms")}
    schema = pa.schema([(name, types[kind]) for name, kind in columns])
    table = pa.Table.from_pylist([{name: row.get(name) for name, _ in columns} for row in rows], schema=schema)
    out = io.BytesIO()
    pq.write_table(table, out, compression="snappy")
    return out.getvalue()


def write_partition(s3, bucket: str, table: str, modality: str, rows: list, columns: list) -> str:
    key = f"{CURATED_PREFIX}{table}/modality={modality}/{PART}"
    s3.put_object(Bucket=bucket, Key=key, Body=to_parquet(rows, columns), ContentType="application/octet-stream")
    return key


# ---------------------------------------------------------------- job

def parse_args(argv: list) -> dict:
    try:
        from awsglue.utils import getResolvedOptions   # in the Glue job
        return getResolvedOptions(argv, list(ARGS))
    except ImportError:
        import argparse
        ap = argparse.ArgumentParser()
        for name in ARGS:
            ap.add_argument(f"--{name}", required=name != "SERVICES_ZIP", default="")
        ap.add_argument("--dry-run", action="store_true")
        return vars(ap.parse_args(argv[1:]))


def load_services(s3, uri: str) -> None:
    """Download the services/ zip and import from it (zipimport handles packages)."""
    import tempfile
    bucket, _, key = uri[len("s3://"):].partition("/")
    path = tempfile.mkdtemp() + "/services.zip"
    s3.download_file(bucket, key, path)
    sys.path.insert(0, path)


def main(argv: list) -> None:
    import boto3
    args = parse_args(argv)
    s3 = boto3.client("s3")
    if args.get("SERVICES_ZIP"):
        load_services(s3, args["SERVICES_ZIP"])
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)
    sources = frozenset(s for s in args["COUNT_SOURCES"].split(",") if s)
    summary = {}
    for modality in [m for m in args["MODALITIES"].split(",") if m]:
        labels = app_label_rows(s3, args["DATA_BUCKET"], modality, sources, now)
        evaluations = evaluation_rows(s3, args["ARTIFACTS_BUCKET"], modality, now)
        summary[modality] = {"labels": len(labels), "usable_labels": sum(r["usable"] for r in labels),
                             "evaluations": len(evaluations)}
        if args.get("dry_run"):
            continue
        write_partition(s3, args["DATA_BUCKET"], "app_labels", modality, labels, APP_LABEL_COLUMNS)
        write_partition(s3, args["DATA_BUCKET"], "model_evaluations", modality, evaluations, EVALUATION_COLUMNS)
    print(json.dumps({"curated_at": now.isoformat(), "tables": summary}))


if __name__ == "__main__":
    main(sys.argv)
