"""Data-contract checks D1-D6 (docs/architecture.md §4.4). Pure functions, no torch."""
from collections import Counter


class ContractError(Exception):
    pass


def check_manifest_hash(source: str, actual_hash: str, allowed: list) -> str:
    """D1: the dataset version must be one the contract lists."""
    if actual_hash not in allowed:
        raise ContractError(f"D1 {source}: dataset version {actual_hash[:12]} is not in the contract "
                            f"(allowed: {[h[:12] for h in allowed]})")
    return f"D1 {source}: version {actual_hash[:12]} ok"


def check_labels(labels, classes) -> str:
    """D2: every label is a known class index."""
    bad = sorted({int(x) for x in labels if not 0 <= int(x) < len(classes)})
    if bad:
        raise ContractError(f"D2: unknown class indices {bad}")
    return "D2: all labels known"


def check_counts(labels, classes, expected: dict, groups=None) -> str:
    """D3: totals and per-class counts within the contract's tolerance."""
    tol = float(expected.get("tolerance", 0.02))
    counts = Counter(classes[int(x)] for x in labels)
    problems = []

    def near(name, actual, want):
        if abs(actual - want) > tol * want:
            problems.append(f"{name}={actual} (expected {want} ±{tol:.0%})")

    near("total", len(labels), expected["total"])
    for cls, want in expected.get("per_class", {}).items():
        near(cls, counts.get(cls, 0), want)
    if groups is not None and "patients" in expected:
        near("patients", len(set(groups)), expected["patients"])
    if problems:
        raise ContractError("D3: " + "; ".join(problems))
    return f"D3: counts ok ({len(labels)} records)"


def check_decoded(n_loaded: int, n_expected: int, max_loss: float = 0.01) -> str:
    """D4: at most max_loss of the records failed to decode."""
    lost = n_expected - n_loaded
    if n_expected and lost / n_expected > max_loss:
        raise ContractError(f"D4: {lost} of {n_expected} records failed to decode")
    return f"D4: {n_loaded}/{n_expected} decoded"


def check_disjoint_groups(splits: dict) -> str:
    """D5: no group (patient, lesion, exam) is in two splits."""
    names = list(splits)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            both = set(splits[a]) & set(splits[b])
            if both:
                raise ContractError(f"D5: {len(both)} groups in both {a} and {b}, e.g. {sorted(both)[:3]}")
    return "D5: splits share no groups"


def check_min_per_class(split_labels: dict, classes, minimum: int) -> str:
    """D6: every class has at least `minimum` records in each evaluated split."""
    problems = []
    for split, labels in split_labels.items():
        counts = Counter(int(x) for x in labels)
        for i, cls in enumerate(classes):
            if counts.get(i, 0) < minimum:
                problems.append(f"{split}/{cls}={counts.get(i, 0)}")
    if problems:
        raise ContractError(f"D6: fewer than {minimum} records: " + ", ".join(problems))
    return f"D6: ≥{minimum} per class in {sorted(split_labels)}"
