import pytest

np = pytest.importorskip("numpy")

from processing import checks  # noqa: E402
from processing.checks import ContractError  # noqa: E402

CLASSES = ["Normal", "Crackle"]


def test_manifest_hash():
    assert "ok" in checks.check_manifest_hash("x", "a" * 64, ["a" * 64])
    with pytest.raises(ContractError, match="D1"):
        checks.check_manifest_hash("x", "b" * 64, ["a" * 64])


def test_labels():
    checks.check_labels([0, 1, 1], CLASSES)
    with pytest.raises(ContractError, match="D2"):
        checks.check_labels([0, 2], CLASSES)


def test_counts_within_tolerance():
    labels = [0] * 98 + [1] * 50
    expected = {"total": 150, "per_class": {"Normal": 100, "Crackle": 50}, "tolerance": 0.02}
    checks.check_counts(labels, CLASSES, expected)
    with pytest.raises(ContractError, match="Normal=90"):
        checks.check_counts([0] * 90 + [1] * 50, CLASSES, {**expected, "total": 140})


def test_counts_patients():
    expected = {"total": 4, "patients": 2, "tolerance": 0.0}
    checks.check_counts([0, 0, 1, 1], CLASSES, expected, groups=["a", "a", "b", "b"])
    with pytest.raises(ContractError, match="patients=1"):
        checks.check_counts([0, 0, 1, 1], CLASSES, expected, groups=["a"] * 4)


def test_decoded():
    checks.check_decoded(99, 100)
    with pytest.raises(ContractError, match="D4"):
        checks.check_decoded(98, 100)


def test_disjoint_groups():
    checks.check_disjoint_groups({"train": ["a", "b"], "val": ["c"], "test": []})
    with pytest.raises(ContractError, match="train and test"):
        checks.check_disjoint_groups({"train": ["a", "b"], "val": ["c"], "test": ["b"]})


def test_min_per_class():
    checks.check_min_per_class({"val": [0, 0, 1, 1]}, CLASSES, 2)
    with pytest.raises(ContractError, match="val/Crackle=1"):
        checks.check_min_per_class({"val": [0, 0, 1]}, CLASSES, 2)
