"""Metrics and the paired, group-wise bootstrap (docs/architecture.md §6.4). numpy only."""
import numpy as np

LUNG_CLASSES = ("Normal", "Crackle", "Wheeze", "Both")


def lung_classes_from_probs(probs, threshold: float = 0.5):
    """(N, 2) [p_crackle, p_wheeze] -> 4-class index: Normal 0, Crackle 1, Wheeze 2, Both 3."""
    probs = np.asarray(probs)
    crackle = (probs[:, 0] >= threshold).astype(int)
    wheeze = (probs[:, 1] >= threshold).astype(int)
    return crackle + 2 * wheeze


def icbhi_score(y_true, y_pred) -> float:
    """Mean of specificity (normal called normal) and sensitivity (abnormal given the right class)."""
    y_true, y_pred = np.asarray(y_true), np.asarray(y_pred)
    normal = y_true == 0
    sp = (y_pred[normal] == 0).mean() if normal.any() else 0.0
    se = (y_pred[~normal] == y_true[~normal]).mean() if (~normal).any() else 0.0
    return float((se + sp) / 2)


def macro_f1(y_true, y_pred, n_classes: int) -> float:
    y_true, y_pred = np.asarray(y_true), np.asarray(y_pred)
    scores = []
    for c in range(n_classes):
        tp = np.sum((y_pred == c) & (y_true == c))
        fp = np.sum((y_pred == c) & (y_true != c))
        fn = np.sum((y_pred != c) & (y_true == c))
        denom = 2 * tp + fp + fn
        scores.append(2 * tp / denom if denom else 0.0)
    return float(np.mean(scores))


def accuracy(y_true, y_pred) -> float:
    return float(np.mean(np.asarray(y_true) == np.asarray(y_pred))) if len(y_true) else 0.0


def lung_metrics(y_true, y_pred) -> dict:
    return {
        "icbhi_score": icbhi_score(y_true, y_pred),
        "macro_f1": macro_f1(y_true, y_pred, len(LUNG_CLASSES)),
        "accuracy": accuracy(y_true, y_pred),
        "n": int(len(y_true)),
    }


def paired_bootstrap(y_true, pred_a, pred_b, groups, metric_fn, samples: int = 1000, seed: int = 42) -> dict:
    """Resample groups (patients) with replacement; metric for A, B and A - B on each resample.

    Returns point values and 95% percentile intervals. pred_b may be None (no champion): then only A.
    """
    y_true, pred_a = np.asarray(y_true), np.asarray(pred_a)
    pred_b = None if pred_b is None else np.asarray(pred_b)
    groups = np.asarray(groups)
    unique = np.unique(groups)
    members = [np.flatnonzero(groups == g) for g in unique]
    rng = np.random.default_rng(seed)
    a_vals, b_vals, diffs = [], [], []
    for _ in range(samples):
        pick = rng.integers(0, len(unique), len(unique))
        idx = np.concatenate([members[i] for i in pick])
        a = metric_fn(y_true[idx], pred_a[idx])
        a_vals.append(a)
        if pred_b is not None:
            b = metric_fn(y_true[idx], pred_b[idx])
            b_vals.append(b)
            diffs.append(a - b)

    def interval(values):
        return [float(np.percentile(values, 2.5)), float(np.percentile(values, 97.5))]

    out = {"samples": samples, "groups": int(len(unique)), "seed": seed,
           "candidate": metric_fn(y_true, pred_a), "candidate_ci95": interval(a_vals)}
    if pred_b is not None:
        out.update(champion=metric_fn(y_true, pred_b), champion_ci95=interval(b_vals),
                   diff=out["candidate"] - metric_fn(y_true, pred_b), diff_ci95=interval(diffs))
    return out


# ---------------------------------------------------------------- binary (heart's audible_abnormal head)

def sensitivity(y_true, prob, threshold: float) -> float:
    y_true, flagged = np.asarray(y_true) > 0.5, np.asarray(prob) >= threshold
    return float(flagged[y_true].mean()) if y_true.any() else 0.0


def specificity(y_true, prob, threshold: float) -> float:
    y_true, flagged = np.asarray(y_true) > 0.5, np.asarray(prob) >= threshold
    return float((~flagged[~y_true]).mean()) if (~y_true).any() else 0.0


def roc_auc(y_true, score) -> float:
    """Probability that a random positive scores above a random negative (ties count half)."""
    y_true, score = np.asarray(y_true) > 0.5, np.asarray(score, dtype=float)
    pos, neg = score[y_true], score[~y_true]
    if not len(pos) or not len(neg):
        return 0.5
    order = np.argsort(np.concatenate([pos, neg]), kind="mergesort")
    ranks = np.empty(len(order))
    combined = np.concatenate([pos, neg])[order]
    # average ranks over ties
    i = 0
    while i < len(combined):
        j = i
        while j + 1 < len(combined) and combined[j + 1] == combined[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2 + 1
        i = j + 1
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def heart_metrics(y_abnormal, prob_abnormal, threshold: float) -> dict:
    return {
        "sensitivity": sensitivity(y_abnormal, prob_abnormal, threshold),
        "specificity": specificity(y_abnormal, prob_abnormal, threshold),
        "roc_auc": roc_auc(y_abnormal, prob_abnormal),
        "n": int(len(y_abnormal)),
        "n_abnormal": int((np.asarray(y_abnormal) > 0.5).sum()),
    }


# ---------------------------------------------------------------- multiclass (ear, skin)

def class_recall(y_true, y_pred, cls: int) -> float:
    y_true, y_pred = np.asarray(y_true), np.asarray(y_pred)
    rows = y_true == cls
    return float((y_pred[rows] == cls).mean()) if rows.any() else 0.0


def multiclass_metrics(y_true, y_pred, classes, recall_of=()) -> dict:
    out = {"macro_f1": macro_f1(y_true, y_pred, len(classes)), "accuracy": accuracy(y_true, y_pred)}
    for name in recall_of:
        out[f"{name.lower()}_recall"] = class_recall(y_true, y_pred, list(classes).index(name))
    out["n"] = int(len(y_true))
    return out
