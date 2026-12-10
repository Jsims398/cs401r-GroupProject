"""Evaluate step for lung: candidate vs champion ONNX on the same held-out patients (§6.4)."""
import json
from pathlib import Path

import numpy as np

from evaluation import gate, metrics
from mlcommon import contract, log, metric

PRIMARY = "icbhi_score"
GUARDRAILS = {"macro_f1": gate.GUARDRAIL_MAX_DROP}
SPEC_CONTRACT_KEYS = ("classes", "outputs", "class_encoding", "inference", "audio_preprocessing", "spectrogram")
PARITY_TOL = 1e-4


def onnx_probs(model_dir: Path, X: np.ndarray, batch: int = 256) -> np.ndarray:
    """sigmoid(logits) from the only *.onnx in model_dir, run with onnxruntime on CPU."""
    import onnxruntime as ort
    onnx_files = sorted(model_dir.glob("*.onnx"))
    if len(onnx_files) != 1:
        raise ValueError(f"expected one .onnx in {model_dir}, found {[p.name for p in onnx_files]}")
    session = ort.InferenceSession(str(onnx_files[0]), providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name
    out = [session.run(None, {name: X[i:i + batch].astype(np.float32)})[0] for i in range(0, len(X), batch)]
    logits = np.concatenate(out) if out else np.zeros((0, 2), np.float32)
    return 1 / (1 + np.exp(-logits))


def parity(model_dir: Path, X: np.ndarray, n: int = 32) -> dict:
    """PyTorch weights vs the exported ONNX on the same inputs."""
    import torch
    from dxai.core import SoundCNN
    weights = next(model_dir.glob("*_weights.pth"))
    model = SoundCNN(in_channels=X.shape[1], num_outputs=2)
    model.load_state_dict(torch.load(weights, map_location="cpu"))
    model.eval()
    sample = X[:n].astype(np.float32)
    with torch.no_grad():
        torch_probs = torch.sigmoid(model(torch.from_numpy(sample))).numpy()
    diff = float(np.max(np.abs(torch_probs - onnx_probs(model_dir, sample)))) if len(sample) else 0.0
    return {"max_abs_diff": diff, "tolerance": PARITY_TOL, "ok": diff <= PARITY_TOL, "samples": int(len(sample))}


def _spec(model_dir: Path) -> dict:
    specs = list(model_dir.glob("*_spec.json"))
    return json.loads(specs[0].read_text(encoding="utf-8")) if specs else {}


def spec_diff(candidate: dict, champion: dict) -> list:
    return [k for k in SPEC_CONTRACT_KEYS if candidate.get(k) != champion.get(k)]


def evaluate(model_dir: Path, data_dir: Path, champion_dir: Path | None, champion_info: dict | None,
             quick: bool, min_improvement: float = 0.0, samples: int = 1000) -> dict:
    test = np.load(data_dir / "test.npz")
    X, y, groups = test["X"], test["y"], test["groups"]
    cand_spec = _spec(model_dir)
    threshold = float(cand_spec.get("inference", {}).get("threshold", 0.5))
    cand_pred = metrics.lung_classes_from_probs(onnx_probs(model_dir, X), threshold)

    champ_pred, champ_spec = None, {}
    if champion_dir is not None:
        champ_spec = _spec(champion_dir)
        champ_threshold = float(champ_spec.get("inference", {}).get("threshold", 0.5))
        champ_pred = metrics.lung_classes_from_probs(onnx_probs(champion_dir, X), champ_threshold)

    if quick:
        samples = min(samples, 200)
    boot = {name: metrics.paired_bootstrap(y, cand_pred, champ_pred, groups,
                                           lambda t, p, n=name: metrics.lung_metrics(t, p)[n], samples)
            for name in (PRIMARY, *GUARDRAILS)}
    par = parity(model_dir, X)
    c = contract("lung")
    decision = gate.decide(PRIMARY, boot, GUARDRAILS, par["ok"], champion_dir is not None, min_improvement,
                           c.get("first_model_floors"), quick)

    card = json.loads((model_dir / "data_card.json").read_text(encoding="utf-8")) \
        if (model_dir / "data_card.json").exists() else {}
    result = {
        "modality": "lung",
        "quick": quick,
        "primary_metric": PRIMARY,
        "candidate": {"metrics": metrics.lung_metrics(y, cand_pred), "release_version": cand_spec.get("release_version")},
        "champion": None if champion_info is None else {**champion_info,
                                                         "metrics": metrics.lung_metrics(y, champ_pred)},
        "bootstrap": boot,
        "parity": par,
        "needs_code_changes": bool(champion_dir is not None and spec_diff(cand_spec, champ_spec)),
        "spec_differences": spec_diff(cand_spec, champ_spec) if champion_dir is not None else [],
        "champion_test_overlap_possible": champion_info is not None and champion_info.get("source") != "pipeline",
        "field_test": field_test(model_dir, data_dir, champion_dir, threshold),
        "data_sources": card.get("sources", {}),
        "gate": decision,
    }
    # SageMaker model-quality style block, attached to the model package as ModelMetrics.
    result["metrics"] = {k: {"value": v} for k, v in result["candidate"]["metrics"].items()}
    for name, value in result["candidate"]["metrics"].items():
        metric(f"test_{name}", f"{value:.4f}")
    log(f"gate passed={decision['passed']}: {decision['reasons'] or 'all checks ok'}")
    return result


def field_test(model_dir: Path, data_dir: Path, champion_dir: Path | None, threshold: float):
    path = data_dir / "field_test.npz"
    if not path.exists():
        return None
    z = np.load(path)
    if len(z["y"]) == 0:
        return {"n": 0}
    out = {"n": int(len(z["y"])),
           "candidate": metrics.lung_metrics(z["y"], metrics.lung_classes_from_probs(onnx_probs(model_dir, z["X"]), threshold))}
    if champion_dir is not None:
        out["champion"] = metrics.lung_metrics(z["y"], metrics.lung_classes_from_probs(onnx_probs(champion_dir, z["X"])))
    return out
