"""Feature Store records written by Prepare (ml/processing/features.py, architecture.md §16)."""
import csv
import json
import re

import pytest

np = pytest.importorskip("numpy")

from processing import features as F  # noqa: E402

RUN = {"event_time": "2026-12-09T22:00:00Z", "execution_id": "abc123", "code_version": "0c9e2fa47f25"}
NAME = re.compile(r"^[a-zA-Z0-9]([-_]*[a-zA-Z0-9]){0,63}$")   # Feature Store's rule for feature names


def test_spec_is_valid_for_feature_store():
    spec = F.spec()
    for kind in ("audio", "image"):
        names = [n for n, _, _ in spec["common"] + spec[kind]]
        assert len(names) == len(set(names))
        assert all(NAME.match(n) for n in names)
        assert {t for _, t, _ in spec["common"] + spec[kind]} <= {"String", "Integral", "Fractional"}
    assert spec["record_identifier"] == "sample_id" and spec["event_time"] == "event_time"
    assert set(spec["kinds"]) == {"lung", "heart", "ear", "skin"}


def test_audio_features_describe_the_spectrum():
    mel = np.zeros((64, 10))
    mel[50:, :] = 3.0                 # energy in the high bands
    mel[:, :3] += 1.0                 # three louder frames
    f = F.audio_features(np.stack([mel, np.full((64, 10), 0.5)]))
    assert f["spectral_centroid"] > 50
    assert f["active_frame_fraction"] == pytest.approx(0.3)
    assert f["high_band_mean"] > f["low_band_mean"]
    assert f["delta_abs_mean"] == pytest.approx(0.5)


def _audio_prepared(tmp_path, modality):
    card = {"quick": False, "sources": {"icbhi_2017": "v1", "app_feedback": "20261209T000000Z"}}
    (tmp_path / "data_card.json").write_text(json.dumps(card))
    X = np.random.RandomState(0).randn(3, 2, 64, 20).astype(np.float32)
    y = np.array([0, 2, 1]) if modality == "lung" else np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0]], np.float32)
    ids = ["icbhi_2017/a.wav@0.000-1.000", "icbhi_2017/a.wav@1.000-2.000", "app_feedback/exam-1"]
    np.savez(tmp_path / "train.npz", X=X, y=y, groups=np.array(["101", "101", "app:exam-1"]), ids=np.array(ids))
    return tmp_path


def test_audio_records_match_the_feature_group(tmp_path):
    rows = F.records("lung", _audio_prepared(tmp_path, "lung"), None, RUN)
    F.check("lung", rows)
    assert [r["label"] for r in rows] == ["Normal", "Wheeze", "Crackle"]
    assert [r["source"] for r in rows] == ["icbhi_2017", "icbhi_2017", "app_feedback"]
    assert [r["source_version"] for r in rows] == ["v1", "v1", "20261209T000000Z"]
    assert rows[0]["pipeline_execution_id"] == "abc123" and rows[0]["quick"] == 0


def test_heart_label_is_the_audible_abnormal_head(tmp_path):
    rows = F.records("heart", _audio_prepared(tmp_path, "heart"), None, RUN)
    assert [(r["label"], r["label_index"]) for r in rows] == [("normal", 0), ("abnormal", 1), ("abnormal", 1)]


def test_image_records(tmp_path):
    from PIL import Image
    images, prepared = tmp_path / "datasets", tmp_path / "prepared"
    (images / "ham10000").mkdir(parents=True)
    (prepared / "app" / "exam-9").mkdir(parents=True)
    Image.new("RGB", (300, 200), (200, 100, 50)).save(images / "ham10000" / "ISIC_1.jpg")
    Image.new("RGB", (80, 64), (10, 10, 10)).save(prepared / "app" / "exam-9" / "photo.png")
    (prepared / "data_card.json").write_text(json.dumps({"quick": True, "sources": {"ham10000": "h"}}))
    with open(prepared / "manifest.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "root", "path", "label", "class", "group"])
        w.writerow(["train", "datasets", "ham10000/ISIC_1.jpg", 4, "MEL", "HAM_1"])
        w.writerow(["field_test", "prepared", "app/exam-9/photo.png", 5, "NV", "app:exam-9"])
    rows = F.records("skin", prepared, images, RUN)
    F.check("skin", rows)
    assert [r["sample_id"] for r in rows] == ["ham10000/ISIC_1.jpg", "app_feedback/exam-9"]
    assert (rows[0]["width"], rows[0]["height"]) == (300, 200)
    assert rows[0]["mean_red"] == pytest.approx(200, abs=1) and rows[0]["sharpness"] == pytest.approx(0, abs=1)
    assert rows[1]["source"] == "app_feedback" and rows[1]["source_version"] == "" and rows[1]["quick"] == 1


def test_check_rejects_duplicates_and_wrong_columns(tmp_path):
    rows = F.records("lung", _audio_prepared(tmp_path, "lung"), None, RUN)
    with pytest.raises(ValueError, match="duplicate"):
        F.check("lung", rows + rows[:1])
    with pytest.raises(ValueError, match="differ"):
        F.check("lung", [{**rows[0], "extra": 1}])


def test_to_record_leaves_out_empty_values():
    record = F.to_record({"sample_id": "x", "source_version": "", "quick": 0, "mel_p05": float("nan"),
                          "mel_p95": 1.5})
    assert record == [{"FeatureName": "sample_id", "ValueAsString": "x"},
                      {"FeatureName": "quick", "ValueAsString": "0"},
                      {"FeatureName": "mel_p95", "ValueAsString": "1.5"}]


def test_terraform_reads_the_same_spec():
    from pathlib import Path
    tf = (Path(__file__).resolve().parents[2] / "infrastructure" / "modules" / "data_catalog" / "main.tf").read_text()
    assert "features.json" in tf and "record_identifier" in tf
