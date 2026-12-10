"""Label selection and snapshots (services/retrain/feedback.py)."""
import datetime as dt
import importlib.util
import json
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from retrain import feedback
from tests.services.retrain_fakes import DATA, put_exam

ROOT = Path(__file__).resolve().parents[2]
SOURCES = frozenset({"confirmed", "review"})
NOW = dt.datetime(2026, 12, 8, 12, 0, 0, tzinfo=dt.timezone.utc)


def load_ml_manifest():
    spec = importlib.util.spec_from_file_location("ml_manifest", ROOT / "ml/datasets/manifest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=DATA)
        yield client


def test_hash_rule_matches_ml_manifest():
    ml = load_ml_manifest()
    entries = [("b/x.jpg", "11"), ("a/label.json", "22"), ("labels.csv", "33")]
    assert feedback.dataset_hash(entries) == ml.dataset_hash(entries)
    assert ml.EXCLUDED == feedback.EXCLUDED


def test_split_is_stable_and_about_one_in_five():
    ids = [f"exam-{i:04d}" for i in range(2000)]
    held = sum(feedback.split_for(i) == "field_test" for i in ids)
    assert 300 < held < 500
    assert all(feedback.split_for(i) == feedback.split_for(i) for i in ids[:50])


@pytest.mark.parametrize("change, reason", [
    ({"truthSource": "guess"}, "source_not_counted"),
    ({"truthLabel": "not_listed"}, "not_listed"),
    ({"truthLabel": "Banana"}, "unknown_label"),
    ({"modality": "skin"}, "wrong_modality"),
    ({"examId": "../evil"}, "bad_exam_id"),
])
def test_parse_label_rejects(change, reason):
    body = {"examId": "e1", "modality": "ear", "truthLabel": "AOM", "truthSource": "confirmed", **change}
    case, why = feedback.parse_label("ear", "app-uploads/labeled/ear/e1/label.json", json.dumps(body).encode(), SOURCES)
    assert case is None and why == reason


def test_heart_and_lung_labels_are_accepted():
    for modality, truth in (("heart", "refer"), ("lung", "both")):
        body = {"examId": "e1", "modality": modality, "truthLabel": truth, "truthSource": "review"}
        case, why = feedback.parse_label(modality, f"app-uploads/labeled/{modality}/e1/label.json",
                                         json.dumps(body).encode(), SOURCES)
        assert why is None and case.truth_label == truth


def test_usable_cases_skips_incomplete_and_unlabelled(s3):
    put_exam(s3, "ear", "good")
    put_exam(s3, "ear", "incomplete", complete=False)
    put_exam(s3, "ear", "nolabel", label=False)
    put_exam(s3, "ear", "other", truth="not_listed")
    cases, raw, skipped = feedback.usable_cases(s3, DATA, "ear", SOURCES)
    assert set(cases) == {"good"}
    assert skipped == {"exam_incomplete": 1, "not_listed": 1}
    assert raw["good"] == ["app-uploads/raw/ear/good/ear_1.jpg", "app-uploads/raw/ear/good/metadata.json"]


def test_snapshot_layout_manifest_and_started_marker(s3, tmp_path):
    for i in range(3):
        put_exam(s3, "ear", f"e{i}")
    cases, raw, skipped = feedback.usable_cases(s3, DATA, "ear", SOURCES)
    name = feedback.snapshot_name(NOW)
    manifest = feedback.write_snapshot(s3, DATA, "ear", cases, raw, name, skipped, "tester", NOW)

    root = f"datasets/ear/app_feedback/{name}/"
    keys = {o["Key"][len(root):] for o in s3.list_objects_v2(Bucket=DATA, Prefix=root)["Contents"]}
    assert {"e0/ear_1.jpg", "e0/metadata.json", "e0/label.json", "labels.csv",
            "_source.json", "_manifest.json"} <= keys
    assert manifest["file_count"] == 3 * 3 + 1

    # The manifest verifies with the ml/ tool on a local copy, exactly like a public dataset.
    for key in keys:
        target = tmp_path / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(s3.get_object(Bucket=DATA, Key=root + key)["Body"].read())
    assert load_ml_manifest().verify_folder(tmp_path) == []

    # Not "used" until a run was started on it.
    assert feedback.last_started_snapshot(s3, DATA, "ear") == (None, set())
    feedback.mark_started(s3, DATA, "ear", name, {"pipeline_execution_arn": "x"})
    assert feedback.last_started_snapshot(s3, DATA, "ear") == (name, {"e0", "e1", "e2"})


def test_labels_csv_has_split_and_predictions(s3):
    put_exam(s3, "skin", "s1", truth="MEL", shadowModelVersion="7", shadow={"label": "NV"})
    cases, raw, skipped = feedback.usable_cases(s3, DATA, "skin", SOURCES)
    name = feedback.snapshot_name(NOW)
    feedback.write_snapshot(s3, DATA, "skin", cases, raw, name, skipped, "tester", NOW)
    csv_text = s3.get_object(Bucket=DATA, Key=f"datasets/skin/app_feedback/{name}/labels.csv")["Body"].read().decode()
    header, row = csv_text.strip().split("\n")
    record = dict(zip(header.split(","), row.split(",")))
    assert record["truth_label"] == "MEL" and record["shadow_label"] == "NV" and record["shadow_model_version"] == "7"
    assert record["split"] == feedback.split_for("s1") and record["input_files"] == "skin_1.jpg"
