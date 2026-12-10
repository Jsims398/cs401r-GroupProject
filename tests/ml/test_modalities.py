"""Heart, ear and skin evaluation pieces that need numpy only (no torch, no onnxruntime)."""
import csv
import json

import pytest

np = pytest.importorskip("numpy")

from evaluation import common, metrics  # noqa: E402


def test_sensitivity_specificity_at_threshold():
    y = np.array([1, 1, 0, 0, 0])
    prob = np.array([0.9, 0.3, 0.4, 0.2, 0.1])
    assert metrics.sensitivity(y, prob, 0.35) == 0.5
    assert metrics.specificity(y, prob, 0.35) == pytest.approx(2 / 3)
    assert metrics.sensitivity(y, prob, 0.25) == 1.0


def test_roc_auc_matches_pairwise_definition():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 200)
    score = rng.random(200) + 0.3 * y
    score[:20] = 0.5  # ties
    pos, neg = score[y == 1], score[y == 0]
    pairwise = np.mean([(p > n) + 0.5 * (p == n) for p in pos for n in neg])
    assert metrics.roc_auc(y, score) == pytest.approx(pairwise)
    assert metrics.roc_auc(np.ones(3), np.array([0.1, 0.2, 0.3])) == 0.5   # one class only


def test_multiclass_metrics_with_class_recall():
    classes = ["A", "MEL", "C"]
    y = np.array([0, 1, 1, 2])
    pred = np.array([0, 1, 0, 2])
    out = metrics.multiclass_metrics(y, pred, classes, recall_of=("MEL",))
    assert out["mel_recall"] == 0.5 and out["accuracy"] == 0.75 and out["n"] == 4


def fake_modality(threshold_key="t"):
    """Predictions are the inputs themselves; metric = accuracy at the spec's threshold."""
    def predict(model_dir, inputs, spec):
        return np.asarray(inputs) * (2.0 if model_dir.name == "candidate" else 1.0)

    def m(y, pred, spec):
        t = spec.get(threshold_key, 0.5)
        return {"acc": metrics.accuracy(y, (np.asarray(pred) >= t).astype(int)), "n": int(len(y))}

    return common.Modality(name="heart", primary="acc", guardrails={}, spec_keys=("inference",),
                           predict=predict, metrics=m,
                           parity=lambda d, x: common.parity_result(np.zeros(2), np.zeros(2)))


def test_common_evaluate_scores_each_model_with_its_own_thresholds(tmp_path):
    cand, champ = tmp_path / "candidate", tmp_path / "champion"
    for d, t in ((cand, 0.5), (champ, 0.5)):
        d.mkdir()
        (d / "x_spec.json").write_text(json.dumps({"t": t, "inference": {"threshold": t}}))
    y = np.array([1, 1, 0, 0] * 10)
    x = np.array([0.4, 0.3, 0.1, 0.2] * 10)     # champion (x1) misses both positives, candidate (x2) gets all
    groups = np.arange(40).astype(str)
    out = common.evaluate(fake_modality(), cand, tmp_path, (x, y, groups), None, champ,
                          {"arn": "arn:1", "source": "app"}, quick=False, samples=50)
    assert out["candidate"]["metrics"]["acc"] == 1.0 and out["champion"]["metrics"]["acc"] == 0.5
    assert out["bootstrap"]["acc"]["diff"] == 0.5
    assert out["gate"]["passed"] and out["champion_test_overlap_possible"] is True
    assert out["spec_differences"] == [] and out["field_test"] is None


def test_common_evaluate_flags_spec_differences(tmp_path):
    cand, champ = tmp_path / "candidate", tmp_path / "champion"
    for d, t in ((cand, 0.3), (champ, 0.5)):
        d.mkdir()
        (d / "x_spec.json").write_text(json.dumps({"t": t, "inference": {"threshold": t}}))
    y, x = np.array([1, 0] * 10), np.array([0.2, 0.1] * 10)
    out = common.evaluate(fake_modality(), cand, tmp_path, (x, y, np.arange(20).astype(str)), (x, y), champ,
                          {"arn": "arn:1", "source": "app"}, quick=True, samples=20)
    assert out["needs_code_changes"] and out["spec_differences"] == ["inference"]
    assert out["field_test"]["n"] == 20
    assert "Quick run: never registered" in out["gate"]["reasons"]


def test_read_manifest_resolves_both_roots(tmp_path):
    from processing.images import read_manifest
    data, images = tmp_path / "prepared", tmp_path / "images"
    data.mkdir()
    with open(data / "manifest.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["split", "root", "path", "label", "class", "group"])
        w.writeheader()
        w.writerow({"split": "test", "root": "datasets", "path": "ham10000/images/a.jpg", "label": 4,
                    "class": "MEL", "group": "HAM_1"})
        w.writerow({"split": "field_test", "root": "prepared", "path": "app/e1/x.jpg", "label": 0,
                    "class": "AKIEC", "group": "app:e1"})
    paths, y, g = read_manifest(data, images, "test")
    assert paths == [str(images / "ham10000/images/a.jpg")] and y.tolist() == [4] and g.tolist() == ["HAM_1"]
    paths, _, _ = read_manifest(data, images, "field_test")
    assert paths == [str(data / "app/e1/x.jpg")]
