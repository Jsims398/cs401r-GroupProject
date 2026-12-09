"""Evaluate step for heart (§6.4): sensitivity of audible_abnormal at the spec's threshold (0.35)
is the primary metric; specificity at that threshold and ROC-AUC are guardrails. The app's full
decision rule (refer if abnormal >= 0.35 or diastolic >= 0.5) is reported too."""
from pathlib import Path

import numpy as np

from evaluation import common, gate, metrics as M

HEADS = ("audible_abnormal", "has_systolic_murmur", "has_diastolic_murmur")


def thresholds(spec: dict) -> dict:
    t = spec.get("inference", {}).get("thresholds", {})
    return {"audible_abnormal": float(t.get("audible_abnormal", 0.35)),
            "has_diastolic_murmur": float(t.get("has_diastolic_murmur", 0.5))}


def predict(model_dir: Path, X: np.ndarray, spec: dict) -> np.ndarray:
    return 1 / (1 + np.exp(-common.onnx_outputs(model_dir, X, batch=256)))


def metrics(y_abnormal, probs, spec: dict) -> dict:
    t = thresholds(spec)
    probs = np.asarray(probs)
    out = M.heart_metrics(y_abnormal, probs[:, 0], t["audible_abnormal"])
    refer = ((probs[:, 0] >= t["audible_abnormal"]) | (probs[:, 2] >= t["has_diastolic_murmur"])).astype(float)
    out["refer_sensitivity"] = M.sensitivity(y_abnormal, refer, 0.5)
    out["refer_specificity"] = M.specificity(y_abnormal, refer, 0.5)
    return out


def parity(model_dir: Path, X: np.ndarray, n: int = 32) -> dict:
    import torch
    from dxai.core import SoundCNN
    model = SoundCNN(in_channels=X.shape[1], num_outputs=len(HEADS))
    model.load_state_dict(torch.load(next(model_dir.glob("*_weights.pth")), map_location="cpu"))
    model.eval()
    sample = X[:n].astype(np.float32)
    with torch.no_grad():
        torch_probs = torch.sigmoid(model(torch.from_numpy(sample))).numpy()
    return common.parity_result(torch_probs, predict(model_dir, sample, {}))


MODALITY = common.Modality(
    name="heart", primary="sensitivity",
    guardrails={"specificity": gate.GUARDRAIL_MAX_DROP, "roc_auc": gate.GUARDRAIL_MAX_DROP},
    spec_keys=("heads", "audio_preprocessing", "spectrogram", "inference"),
    predict=predict, metrics=metrics, parity=parity)


def _load(path: Path):
    z = np.load(path)
    rows = z["mask"][:, 0] > 0          # every row has an audible_abnormal label today; be safe
    return z["X"][rows], z["y"][rows, 0], z["groups"][rows]


def evaluate(model_dir: Path, data_dir: Path, champion_dir, champion_info, quick: bool,
             min_improvement: float = 0.0, samples: int = 1000, **_) -> dict:
    X, y, groups = _load(data_dir / "test.npz")
    field = None
    if (data_dir / "field_test.npz").exists():
        fX, fy, _ = _load(data_dir / "field_test.npz")
        field = (fX, fy)
    return common.evaluate(MODALITY, model_dir, data_dir, (X, y, groups), field, champion_dir, champion_info,
                           quick, min_improvement, samples)
