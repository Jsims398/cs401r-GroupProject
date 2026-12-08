import pytest

from shadow_trials import labels
from shadow_trials.scoring import Rule, decide, mcnemar_exact_p, outcome

RULE = Rule(n_min=6, n_max=10, p_max=0.05)


def counts(both_right=0, only_current_right=0, only_shadow_right=0, both_wrong=0):
    return dict(both_right=both_right, only_current_right=only_current_right,
                only_shadow_right=only_shadow_right, both_wrong=both_wrong)


@pytest.mark.parametrize("truth,current,shadow,expected", [
    ("AOM", "AOM", "AOM", "both_right"),
    ("AOM", "AOM", "COM", "only_current_right"),
    ("AOM", "COM", "AOM", "only_shadow_right"),
    ("AOM", "COM", "Normal", "both_wrong"),
    ("not_listed", "AOM", "COM", "both_wrong"),
])
def test_outcome(truth, current, shadow, expected):
    assert outcome(truth, current, shadow) == expected


def test_allowed_labels_match_app():
    assert labels.ALLOWED["heart"] == ("normal", "refer")
    assert labels.ALLOWED["lung"] == ("normal", "crackle", "wheeze", "both")
    assert labels.ALLOWED["ear"] == ("AOM", "Cerumen", "COM", "Myringosclerosis", "Normal", "not_listed")
    assert labels.ALLOWED["skin"] == ("AKIEC", "BCC", "BKL", "DF", "MEL", "NV", "VASC", "not_listed")


@pytest.mark.parametrize("b,c,p", [
    (10, 1, 0.01171875),
    (5, 5, 1.0),
    (0, 0, 1.0),
    (0, 6, 0.03125),
    (0, 5, 0.0625),
])
def test_mcnemar_exact_p(b, c, p):
    assert mcnemar_exact_p(b, c) == p


def test_mcnemar_symmetric():
    assert mcnemar_exact_p(1, 10) == mcnemar_exact_p(10, 1)


def test_below_n_min_stays_open():
    assert decide(counts(only_shadow_right=5), RULE) == "open"


def test_shadow_significantly_better_promotes():
    assert decide(counts(only_shadow_right=6), RULE) == "promote"


def test_shadow_better_not_significant_stays_open_below_n_max():
    assert decide(counts(both_right=3, only_current_right=1, only_shadow_right=4), RULE) == "open"


def test_not_significant_at_n_max_retires():
    assert decide(counts(both_right=4, only_current_right=2, only_shadow_right=4), RULE) == "retire"


def test_current_better_at_n_max_retires():
    assert decide(counts(both_right=2, only_current_right=8), RULE) == "retire"


def test_significant_but_current_better_never_promotes():
    assert decide(counts(only_current_right=6), RULE) == "open"
