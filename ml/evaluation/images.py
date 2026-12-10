"""Evaluate step for ear and skin (§6.4): macro-F1 is the primary metric; accuracy (both) and
melanoma recall (skin) are guardrails. Images get the library's inference transforms
(Resize 256, CenterCrop 224, ImageNet normalisation), the preprocessing in the spec."""
from pathlib import Path

import numpy as np

from evaluation import common, gate, metrics as M
from processing.images import read_manifest

CLASSES = {
    "ear": ["AOM", "Cerumen", "COM", "Myringosclerosis", "Normal"],
    "skin": ["AKIEC", "BCC", "BKL", "DF", "MEL", "NV", "VASC"],
}
RECALL_OF = {"ear": (), "skin": ("MEL",)}
SPEC_KEYS = ("classes", "num_classes", "class_encoding", "image_preprocessing", "inference")


def load_images(paths) -> np.ndarray:
    from PIL import Image
    from dxai.image_base import build_image_transforms
    transform = build_image_transforms(augment=False)
    return np.stack([transform(Image.open(p).convert("RGB")).numpy() for p in paths]).astype(np.float32) \
        if len(paths) else np.zeros((0, 3, 224, 224), np.float32)


def logits(model_dir: Path, paths, batch: int = 64) -> np.ndarray:
    out = [common.onnx_outputs(model_dir, load_images(paths[i:i + batch]), batch) for i in range(0, len(paths), batch)]
    return np.concatenate(out) if out else np.zeros((0, 1), np.float32)


def make(modality: str) -> common.Modality:
    classes, recall_of = CLASSES[modality], RECALL_OF[modality]

    def predict(model_dir: Path, paths, spec: dict) -> np.ndarray:
        return logits(model_dir, list(paths)).argmax(axis=1)

    def metrics(y, pred, spec: dict) -> dict:
        return M.multiclass_metrics(y, pred, classes, recall_of)

    def parity(model_dir: Path, paths, n: int = 32) -> dict:
        import torch
        from dxai.image_base import ImageCNN
        model = ImageCNN(num_classes=len(classes), pretrained=False)
        model.load_state_dict(torch.load(next(model_dir.glob("*_weights.pth")), map_location="cpu"))
        model.eval()
        X = load_images(list(paths)[:n])
        with torch.no_grad():
            torch_probs = torch.softmax(model(torch.from_numpy(X)), dim=1).numpy()
        onnx_logits = common.onnx_outputs(model_dir, X)
        e = np.exp(onnx_logits - onnx_logits.max(axis=1, keepdims=True))
        return common.parity_result(torch_probs, e / e.sum(axis=1, keepdims=True))

    guardrails = {"accuracy": gate.GUARDRAIL_MAX_DROP,
                  **{f"{c.lower()}_recall": gate.GUARDRAIL_MAX_DROP for c in recall_of}}
    return common.Modality(name=modality, primary="macro_f1", guardrails=guardrails, spec_keys=SPEC_KEYS,
                           predict=predict, metrics=metrics, parity=parity)


def evaluate(modality: str, model_dir: Path, data_dir: Path, champion_dir, champion_info, quick: bool,
             min_improvement: float = 0.0, samples: int = 1000, images_root: Path | None = None, **_) -> dict:
    images_root = images_root or data_dir
    paths, y, groups = read_manifest(data_dir, images_root, "test")
    f_paths, f_y, _ = read_manifest(data_dir, images_root, "field_test")
    return common.evaluate(make(modality), model_dir, data_dir, (paths, y, groups), (f_paths, f_y),
                           champion_dir, champion_info, quick, min_improvement, samples)
