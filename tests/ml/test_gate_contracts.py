"""Quality gate wiring: floors in the contracts match what Evaluate measures, the gate fails closed,
and a failed gate surfaces its reasons where SageMaker shows them."""
import pytest

np = pytest.importorskip("numpy")

from evaluation import gate  # noqa: E402
from mlcommon import contract  # noqa: E402


def metrics_of(modality: str) -> tuple:
    """(primary, guardrail names) exactly as the Evaluate step uses them."""
    if modality == "lung":
        from evaluation import lung
        return lung.PRIMARY, set(lung.GUARDRAILS)
    if modality == "heart":
        from evaluation import heart
        return heart.MODALITY.primary, set(heart.MODALITY.guardrails)
    from evaluation import images
    guardrails = {"accuracy"} | {f"{c.lower()}_recall" for c in images.RECALL_OF[modality]}
    return "macro_f1", guardrails


@pytest.mark.parametrize("modality", ["heart", "lung", "ear", "skin"])
def test_floors_cover_exactly_the_gated_metrics(modality):
    """Every gated metric has a floor (one metric alone can be gamed) and no floor names a metric
    that Evaluate does not bootstrap."""
    primary, guardrails = metrics_of(modality)
    floors = contract(modality)["first_model_floors"]
    assert set(floors) == {primary} | guardrails
    assert all(0.0 < v < 1.0 for v in floors.values()), floors


def bootstrap(**lower):
    return {name: {"candidate_ci95": [lo, min(lo + 0.1, 1.0)], "diff": 0.0, "diff_ci95": [0.0, 0.0]}
            for name, lo in lower.items()}


def test_no_champion_checks_every_floor_including_guardrails():
    floors = {"sensitivity": 0.55, "specificity": 0.75}
    # A model that flags everyone: perfect sensitivity, no specificity. Must not pass.
    flag_all = gate.decide("sensitivity", bootstrap(sensitivity=0.99, specificity=0.0), {"specificity": 0.02},
                           parity_ok=True, has_champion=False, floors=floors)
    assert not flag_all["passed"]
    assert any(r.startswith("specificity") for r in flag_all["reasons"])
    good = gate.decide("sensitivity", bootstrap(sensitivity=0.6, specificity=0.8), {"specificity": 0.02},
                       parity_ok=True, has_champion=False, floors=floors)
    assert good["passed"], good["reasons"]


def test_floor_on_an_unevaluated_metric_fails_with_a_reason_not_a_crash():
    out = gate.decide("macro_f1", bootstrap(macro_f1=0.9), {}, parity_ok=True, has_champion=False,
                      floors={"macro_f1": 0.5, "auc": 0.5})
    assert not out["passed"]
    assert out["reasons"] == ["auc: has a floor but was not evaluated (floors must name the primary or a "
                              "guardrail metric)"]


def test_parity_failure_blocks_even_a_big_win():
    boot = {"macro_f1": {"diff_ci95": [0.2, 0.3], "diff": 0.25, "candidate_ci95": [0.8, 0.9]}}
    out = gate.decide("macro_f1", boot, {}, parity_ok=False, has_champion=True)
    assert not out["passed"] and out["reasons"] == ["ONNX and PyTorch outputs agree"]


def test_ci_crossing_zero_blocks_a_higher_point_estimate():
    """The 2026-12-11 skin run: macro-F1 +0.028 but CI [-0.0077, 0.0656] -> not registered."""
    boot = {"macro_f1": {"diff_ci95": [-0.0077, 0.0656], "diff": 0.028, "candidate_ci95": [0.6, 0.7]},
            "accuracy": {"diff": 0.0127, "diff_ci95": [0, 0.02], "candidate_ci95": [0.7, 0.8]},
            "mel_recall": {"diff": 0.0375, "diff_ci95": [0, 0.07], "candidate_ci95": [0.4, 0.6]}}
    out = gate.decide("macro_f1", boot, {"accuracy": 0.02, "mel_recall": 0.02}, parity_ok=True, has_champion=True)
    assert not out["passed"]
    assert len(out["reasons"]) == 1 and out["reasons"][0].startswith("macro_f1: 95% CI")


def test_fail_writes_the_reason_where_processing_and_training_jobs_read_it(tmp_path, monkeypatch, capsys):
    import mlcommon
    (tmp_path / "output").mkdir()
    files = (tmp_path / "output" / "failure", tmp_path / "output" / "message")
    monkeypatch.setattr(mlcommon, "FAILURE_FILES", files)
    with pytest.raises(SystemExit) as exit_info:
        mlcommon.fail("gate failed: macro_f1: 95% CI ...")
    assert exit_info.value.code == 1
    assert [f.read_text(encoding="utf-8") for f in files] == ["gate failed: macro_f1: 95% CI ..."] * 2
    assert "FAILED: gate failed" in capsys.readouterr().err


def test_fail_outside_sagemaker_writes_no_files(tmp_path, monkeypatch):
    import mlcommon
    files = (tmp_path / "missing" / "failure", tmp_path / "missing" / "message")
    monkeypatch.setattr(mlcommon, "FAILURE_FILES", files)
    with pytest.raises(SystemExit):
        mlcommon.fail("x")
    assert not (tmp_path / "missing").exists()
