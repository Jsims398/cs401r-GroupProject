"""Glue curation job rows (ml/glue/curate.py, architecture.md §16)."""
import datetime as dt
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("curate", ROOT / "ml" / "glue" / "curate.py")
curate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(curate)

NOW = dt.datetime(2026, 12, 9, 22, 0, 0)
SOURCES = frozenset({"confirmed", "review"})
EXAM = "5ee5e7e1-0dff-42f0-9c95-8c07e8aced06"
KEY = f"app-uploads/labeled/ear/{EXAM}/label.json"


def _label(**over):
    doc = {"examId": EXAM, "modality": "ear", "truthLabel": "AOM", "truthSource": "confirmed",
           "reviewerId": "r1", "labeledAtMs": 1765000000000, "modelVersion": "baseline-1",
           "current": {"label": "AOM"}, "shadowModelVersion": "v2", "shadow": {"label": "Normal"}}
    doc.update(over)
    return json.dumps(doc).encode()


def test_usable_label_with_model_and_shadow_correctness():
    row = curate.label_row("ear", KEY, _label(), SOURCES, {EXAM: ["image.jpg"]}, NOW)
    assert row["usable"] and row["skip_reason"] == ""
    assert row["current_correct"] is True and row["shadow_correct"] is False
    assert row["input_files"] == 1 and row["exam_complete"]
    assert row["split"] in ("train", "field_test")
    assert row["labeled_at"] == dt.datetime(2025, 12, 6, 5, 46, 40)


@pytest.mark.parametrize("over, exams, reason", [
    ({}, {}, "exam_incomplete"),
    ({"truthSource": "guess"}, {EXAM: ["a.jpg"]}, "source_not_counted"),
    ({"truthLabel": "not_listed"}, {EXAM: ["a.jpg"]}, "not_listed"),
    ({"modality": "skin"}, {EXAM: ["a.jpg"]}, "wrong_modality"),
])
def test_skipped_labels_use_the_trigger_rules(over, exams, reason):
    row = curate.label_row("ear", KEY, _label(**over), SOURCES, exams, NOW)
    assert not row["usable"] and row["skip_reason"] == reason
    assert row["current_correct"] is None and row["shadow_correct"] is None


def test_bad_json_still_gives_a_row():
    row = curate.label_row("ear", KEY, b"{not json", SOURCES, {}, NOW)
    assert row["exam_id"] == EXAM and row["skip_reason"] == "bad_json" and row["labeled_at"] is None


EVALUATION = {
    "modality": "lung", "quick": True, "primary_metric": "icbhi_score",
    "candidate": {"metrics": {"icbhi_score": 0.40, "macro_f1": 0.19, "n": 151}},
    "champion": {"version": 1, "release_version": "baseline-1", "metrics": {"icbhi_score": 0.53}},
    "bootstrap": {"icbhi_score": {"diff": -0.13, "diff_ci95": [-0.26, -0.01]}},
    "parity": {"max_abs_diff": 1.3e-7, "ok": True},
    "champion_test_overlap_possible": True,
    "data_sources": {"icbhi_2017": "4025"},
    "gate": {"passed": False, "reasons": ["icbhi_score: CI below 0", "Quick run: never registered"]},
}


def test_evaluation_row():
    key = "models/lung/runs/cbf0r5hblphe/evaluation/evaluation.json"
    when = dt.datetime(2026, 12, 9, 21, 53, tzinfo=dt.timezone.utc)
    row = curate.evaluation_row(key, EVALUATION, when, NOW)
    assert row["execution_id"] == "cbf0r5hblphe" and row["evaluated_at"] == dt.datetime(2026, 12, 9, 21, 53)
    assert (row["candidate_primary"], row["champion_primary"]) == (0.40, 0.53)
    assert (row["diff_ci_low"], row["diff_ci_high"]) == (-0.26, -0.01)
    assert row["gate_passed"] is False and "Quick run" in row["gate_reasons"]
    assert row["champion_version"] == 1 and row["test_n"] == 151 and row["parity_ok"] is True
    assert json.loads(row["candidate_metrics"])["macro_f1"] == 0.19


def test_rows_have_exactly_the_table_columns():
    label = curate.label_row("ear", KEY, _label(), SOURCES, {EXAM: ["a.jpg"]}, NOW)
    evaluation = curate.evaluation_row("models/lung/runs/x/evaluation/evaluation.json", EVALUATION, NOW, NOW)
    assert list(label) == [c for c, _ in curate.APP_LABEL_COLUMNS]
    assert list(evaluation) == [c for c, _ in curate.EVALUATION_COLUMNS]


def test_glue_tables_in_terraform_have_the_same_columns():
    tf = (ROOT / "infrastructure" / "modules" / "data_catalog" / "main.tf").read_text(encoding="utf-8")
    for table, columns in (("app_labels", curate.APP_LABEL_COLUMNS), ("model_evaluations", curate.EVALUATION_COLUMNS)):
        block = re.search(rf'\b{table}\s*=\s*\[\n(.*?)\n\s*\]', tf, re.S)
        assert block, table
        assert re.findall(r'\["(\w+)",\s*"(\w+)"\]', block.group(1)) == columns


def test_parquet_round_trip():
    pa = pytest.importorskip("pyarrow.parquet")
    import io
    row = curate.label_row("ear", KEY, _label(), SOURCES, {EXAM: ["a.jpg"]}, NOW)
    table = pa.read_table(io.BytesIO(curate.to_parquet([row], curate.APP_LABEL_COLUMNS)))
    assert table.num_rows == 1 and table.column("usable").to_pylist() == [True]
    assert str(table.schema.field("labeled_at").type) == "timestamp[ms]"
