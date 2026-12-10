import pytest

np = pytest.importorskip("numpy")

from evaluation import gate, metrics  # noqa: E402


def test_lung_classes_from_probs():
    probs = np.array([[0.1, 0.2], [0.9, 0.1], [0.2, 0.7], [0.6, 0.6]])
    assert metrics.lung_classes_from_probs(probs).tolist() == [0, 1, 2, 3]


def test_icbhi_score_perfect_and_all_normal():
    y = np.array([0, 0, 1, 2, 3])
    assert metrics.icbhi_score(y, y) == 1.0
    # predicting "normal" for everything: specificity 1, sensitivity 0
    assert metrics.icbhi_score(y, np.zeros_like(y)) == 0.5


def test_icbhi_abnormal_needs_the_right_class():
    y = np.array([1, 2])
    assert metrics.icbhi_score(y, np.array([2, 1])) == 0.0  # sp has no normals -> 0, se 0


def test_macro_f1_counts_missing_classes_as_zero():
    y = np.array([0, 0, 1, 1])
    assert metrics.macro_f1(y, y, 2) == 1.0
    assert metrics.macro_f1(y, y, 4) == 0.5


def test_paired_bootstrap_identical_models_have_zero_diff():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 4, 200)
    pred = np.where(rng.random(200) < 0.7, y, 0)
    groups = np.repeat(np.arange(20), 10)
    out = metrics.paired_bootstrap(y, pred, pred, groups, metrics.icbhi_score, samples=100)
    assert out["diff"] == 0.0 and out["diff_ci95"] == [0.0, 0.0]
    assert out["groups"] == 20
    lo, hi = out["candidate_ci95"]
    assert lo <= out["candidate"] <= hi


def test_paired_bootstrap_is_deterministic_and_detects_a_better_model():
    rng = np.random.default_rng(1)
    y = rng.integers(0, 4, 400)
    good = np.where(rng.random(400) < 0.9, y, 0)
    bad = np.where(rng.random(400) < 0.4, y, 0)
    groups = np.repeat(np.arange(40), 10)
    a = metrics.paired_bootstrap(y, good, bad, groups, metrics.icbhi_score, samples=200)
    b = metrics.paired_bootstrap(y, good, bad, groups, metrics.icbhi_score, samples=200)
    assert a == b
    assert a["diff_ci95"][0] > 0


def test_paired_bootstrap_without_champion():
    y = np.array([0, 1, 0, 1])
    out = metrics.paired_bootstrap(y, y, None, np.array([0, 0, 1, 1]), metrics.accuracy, samples=10)
    assert "diff_ci95" not in out and out["candidate"] == 1.0


def boot(diff_lo, diff_hi, diff=None, guard_diff=0.0):
    return {"icbhi_score": {"diff_ci95": [diff_lo, diff_hi], "diff": diff if diff is not None else (diff_lo + diff_hi) / 2,
                            "candidate_ci95": [0.5, 0.7]},
            "macro_f1": {"diff": guard_diff, "diff_ci95": [guard_diff - 0.01, guard_diff + 0.01],
                         "candidate_ci95": [0.3, 0.5]}}


def decide(bootstrap, **kw):
    args = dict(primary="icbhi_score", bootstrap=bootstrap, guardrails={"macro_f1": 0.02},
                parity_ok=True, has_champion=True)
    args.update(kw)
    return gate.decide(**args)


def test_gate_passes_a_clear_improvement():
    result = decide(boot(0.01, 0.08))
    assert result["passed"] and result["reasons"] == []


def test_gate_needs_the_lower_bound_above_min_improvement():
    assert not decide(boot(-0.01, 0.08))["passed"]
    assert not decide(boot(0.01, 0.08), min_improvement=0.02)["passed"]
    assert not decide(boot(0.0, 0.08))["passed"]  # strictly greater


def test_gate_guardrail_may_drop_at_most_two_points():
    assert decide(boot(0.01, 0.08, guard_diff=-0.02))["passed"]
    result = decide(boot(0.01, 0.08, guard_diff=-0.03))
    assert not result["passed"] and "macro_f1" in result["reasons"][0]


def test_gate_fails_on_parity_and_quick():
    assert not decide(boot(0.01, 0.08), parity_ok=False)["passed"]
    result = decide(boot(0.01, 0.08), quick=True)
    assert not result["passed"] and result["reasons"] == ["Quick run: never registered"]


def test_gate_first_model_uses_floors():
    assert not decide(boot(0, 0), has_champion=False)["passed"]  # no floors -> refuse
    assert decide(boot(0, 0), has_champion=False, floors={"icbhi_score": 0.5})["passed"]
    assert not decide(boot(0, 0), has_champion=False, floors={"icbhi_score": 0.55})["passed"]
