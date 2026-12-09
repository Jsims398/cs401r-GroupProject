"""Train step for ear and skin: the library's MobileNetV3-Small transfer learning (image_base).

Two phases as in train_image_model: classifier head only (lr 1e-3), then the whole network (lr 1e-4),
library defaults otherwise (60 epochs, 5 frozen, patience 15, min 10). ImageNet weights come from
DXAI_PRETRAINED_PATH (the `pretrained` channel), never from the internet.

Writes into model_dir (becomes model.tar.gz):
  <m>_cnn.onnx + <m>_cnn.onnx.data   input "image" [B,3,224,224], output "class_logits" (as the app's)
  <m>_cnn_spec.json                  release_version "unreleased" until shipped (§6.3)
  <m>_cnn_weights.pth                for the ONNX/PyTorch parity check
  train_history.json, splits.json, data_card.json
"""
import os
import shutil
from pathlib import Path

from mlcommon import log, metric, write_json
from processing.images import default_workers, read_manifest

SETTINGS = {
    # modality: (library module, rotation used by its transforms, export function name)
    "ear": ("ear", 30, "export_ear_model"),
    "skin": ("skin", 90, "export_skin_model"),
}


def train(modality: str, data: Path, model_dir: Path, max_epochs: int = 60, quick: bool = False,
          batch_size: int = 32, images_root: Path | None = None, **_) -> dict:
    import importlib
    import random
    import numpy as np
    import torch
    from dxai.core import select_device
    from dxai.image_base import build_image_loaders, train_image_model

    module_name, rotation, export_name = SETTINGS[modality]
    lib = importlib.import_module(f"dxai.{module_name}")
    classes = lib.EAR_CLASSES if modality == "ear" else lib.SKIN_CLASSES

    random.seed(42)
    np.random.seed(42)
    torch.manual_seed(42)
    device = select_device()
    log(f"device {device}, torch {torch.__version__}, pretrained {os.environ.get('DXAI_PRETRAINED_PATH', 'internet')}")

    images_root = images_root or data
    tr_paths, tr_y, _ = read_manifest(data, images_root, "train")
    va_paths, va_y, _ = read_manifest(data, images_root, "val")
    paths, labels = tr_paths + va_paths, np.concatenate([tr_y, va_y])
    train_idx, val_idx = np.arange(len(tr_paths)), np.arange(len(tr_paths), len(paths))
    workers = default_workers()
    train_loader, val_loader = build_image_loaders(paths, labels, train_idx, val_idx, num_classes=len(classes),
                                                   rotation=rotation, batch_size=batch_size, num_workers=workers,
                                                   class_names=classes)
    if quick:   # two short epochs: head, then full network
        settings = dict(max_epochs=2, freeze_epochs=1, patience=1, min_epochs=1)
    else:
        settings = dict(max_epochs=max_epochs, freeze_epochs=5, patience=15, min_epochs=10)
    model, train_losses, val_losses, best_epoch = train_image_model(
        train_loader, val_loader, device, classes=classes, num_classes=len(classes), quick=False,
        title_prefix=f"{modality.title()} CNN", **settings)
    for t, v in zip(train_losses, val_losses):
        metric("train_loss", f"{t:.5f}")
        metric("val_loss", f"{v:.5f}")
    metric("best_epoch", best_epoch)

    # The library's export, then the app's layout: weights in <name>.onnx.data, spec marked unreleased.
    model_dir.mkdir(parents=True, exist_ok=True)
    model.cpu().eval()
    getattr(lib, export_name)(model, export_dir=str(model_dir))
    name = f"{modality}_cnn"
    _to_external_data(model_dir / f"{name}.onnx")
    spec_path = model_dir / f"{name}_spec.json"
    import json
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["release_version"] = "unreleased"
    spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    (model_dir / f"{name}.pt").unlink(missing_ok=True)

    history = {"train_loss": train_losses, "val_loss": val_losses, "best_epoch": best_epoch,
               "epochs_run": len(train_losses), **settings, "batch_size": batch_size, "num_workers": workers,
               "quick": quick, "torch": torch.__version__, "device": str(device)}
    write_json(model_dir / "train_history.json", history)
    for f in ("splits.json", "data_card.json"):
        if (data / f).exists():
            shutil.copy(data / f, model_dir / f)
    return history


def _to_external_data(onnx_path: Path) -> None:
    import onnx
    graph = onnx.load(str(onnx_path))
    onnx.save_model(graph, str(onnx_path), save_as_external_data=True, all_tensors_to_one_file=True,
                    location=f"{onnx_path.name}.data")
    onnx.checker.check_model(str(onnx_path))
