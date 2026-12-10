"""The Evaluate flow shared by heart, ear and skin (§6.4); lung has its own copy in evaluation/lung.py.

A modality supplies: how to load the test set, how to turn ONNX outputs into predictions, its
metrics, its primary and guardrail metrics, a parity check, and the spec keys the app depends on.
"""
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from evaluation import gate, metrics as M
from mlcommon import contract, log, metric

PARITY_TOL = 1e-4


@dataclass
class Modality:
    name: str
    primary: str
    guardrails: dict
    spec_keys: tuple
    predict: Callable        # (model_dir, inputs, spec) -> predictions
    metrics: Callable        # (y, predictions, spec) -> {metric: value}
    parity: Callable         # (model_dir, inputs) -> {max_abs_diff, ok, ...}


def onnx_outputs(model_dir: Path, X: np.ndarray, batch: int = 64) -> np.ndarray:
    """Raw outputs of the only *.onnx in model_dir (its .onnx.data, if any, is found next to it)."""
    import onnxruntime as ort
    onnx_files = sorted(model_dir.glob("*.onnx"))
    if len(onnx_files) != 1:
        raise ValueError(f"expected one .onnx in {model_dir}, found {[p.name for p in onnx_files]}")
    session = ort.InferenceSession(str(onnx_files[0]), providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name
    out = [session.run(None, {name: X[i:i + batch].astype(np.float32)})[0] for i in range(0, len(X), batch)]
    return np.concatenate(out) if out else np.zeros((0, 1), np.float32)


def parity_result(torch_out: np.ndarray, onnx_out: np.ndarray) -> dict:
    diff = float(np.max(np.abs(torch_out - onnx_out))) if len(torch_out) else 0.0
    return {"max_abs_diff": diff, "tolerance": PARITY_TOL, "ok": diff <= PARITY_TOL, "samples": int(len(torch_out))}


def read_spec(model_dir: Path) -> dict:
    specs = list(model_dir.glob("*_spec.json"))
    return json.loads(specs[0].read_text(encoding="utf-8")) if specs else {}


def evaluate(m: Modality, model_dir: Path, data_dir: Path, test: tuple, field_test: tuple | None,
             champion_dir: Path | None, champion_info: dict | None, quick: bool,
             min_improvement: float = 0.0, samples: int = 1000) -> dict:
    """test = (inputs, y, groups); field_test = (inputs, y) or None."""
    inputs, y, groups = test
    cand_spec = read_spec(model_dir)
    cand = m.predict(model_dir, inputs, cand_spec)
    champ, champ_spec = None, {}
    if champion_dir is not None:
        champ_spec = read_spec(champion_dir)
        champ = m.predict(champion_dir, inputs, champ_spec)

    if quick:
        samples = min(samples, 200)
    # The champion's own thresholds score the champion: each model is judged by its own decision rule.
    boot = {}
    for name in (m.primary, *m.guardrails):
        cand_fn = lambda t, p, n=name: m.metrics(t, p, cand_spec)[n]
        out = M.paired_bootstrap(y, cand, None, groups, cand_fn, samples)
        if champ is not None:
            champ_fn = lambda t, p, n=name: m.metrics(t, p, champ_spec)[n]
            out = _paired(y, cand, champ, groups, cand_fn, champ_fn, samples)
        boot[name] = out
    par = m.parity(model_dir, inputs)
    c = contract(m.name)
    decision = gate.decide(m.primary, boot, m.guardrails, par["ok"], champion_dir is not None, min_improvement,
                           c.get("first_model_floors"), quick)
    diffs = [k for k in m.spec_keys if cand_spec.get(k) != champ_spec.get(k)] if champion_dir is not None else []

    card = json.loads((model_dir / "data_card.json").read_text(encoding="utf-8")) \
        if (model_dir / "data_card.json").exists() else {}
    result = {
        "modality": m.name,
        "quick": quick,
        "primary_metric": m.primary,
        "candidate": {"metrics": m.metrics(y, cand, cand_spec), "release_version": cand_spec.get("release_version")},
        "champion": None if champion_info is None else {**champion_info, "metrics": m.metrics(y, champ, champ_spec)},
        "bootstrap": boot,
        "parity": par,
        "needs_code_changes": bool(diffs),
        "spec_differences": diffs,
        "champion_test_overlap_possible": champion_info is not None and champion_info.get("source") != "pipeline",
        "field_test": _field_test(m, model_dir, champion_dir, field_test, cand_spec, champ_spec),
        "data_sources": card.get("sources", {}),
        "gate": decision,
    }
    result["metrics"] = {k: {"value": v} for k, v in result["candidate"]["metrics"].items()}
    for name, value in result["candidate"]["metrics"].items():
        metric(f"test_{name}", f"{value:.4f}")
    log(f"gate passed={decision['passed']}: {decision['reasons'] or 'all checks ok'}")
    return result


def _paired(y, cand, champ, groups, cand_fn, champ_fn, samples: int, seed: int = 42) -> dict:
    """paired_bootstrap with a separate metric function per model (each uses its own thresholds)."""
    y, groups = np.asarray(y), np.asarray(groups)
    cand, champ = np.asarray(cand), np.asarray(champ)
    unique = np.unique(groups)
    members = [np.flatnonzero(groups == g) for g in unique]
    rng = np.random.default_rng(seed)
    a_vals, b_vals, diffs = [], [], []
    for _ in range(samples):
        idx = np.concatenate([members[i] for i in rng.integers(0, len(unique), len(unique))])
        a, b = cand_fn(y[idx], cand[idx]), champ_fn(y[idx], champ[idx])
        a_vals.append(a)
        b_vals.append(b)
        diffs.append(a - b)

    def interval(values):
        return [float(np.percentile(values, 2.5)), float(np.percentile(values, 97.5))]

    a, b = cand_fn(y, cand), champ_fn(y, champ)
    return {"samples": samples, "groups": int(len(unique)), "seed": seed, "candidate": a,
            "candidate_ci95": interval(a_vals), "champion": b, "champion_ci95": interval(b_vals),
            "diff": a - b, "diff_ci95": interval(diffs)}


def _field_test(m, model_dir, champion_dir, field_test, cand_spec, champ_spec):
    if field_test is None:
        return None
    inputs, y = field_test
    if len(y) == 0:
        return {"n": 0}
    out = {"n": int(len(y)), "candidate": m.metrics(y, m.predict(model_dir, inputs, cand_spec), cand_spec)}
    if champion_dir is not None:
        out["champion"] = m.metrics(y, m.predict(champion_dir, inputs, champ_spec), champ_spec)
    return out
