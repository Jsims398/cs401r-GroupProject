"""Train step for lung: the library's SoundCNN, sampler and training loop on the Prepare output.

Writes into model_dir (becomes model.tar.gz):
  lung_sound_cnn.onnx [+ .onnx.data]   what the app runs (names match the app's files)
  lung_sound_cnn_spec.json             release_version "unreleased" until shipped (§6.3)
  lung_sound_cnn_weights.pth           for the ONNX/PyTorch parity check
  train_history.json, splits.json, data_card.json
"""
import shutil
from pathlib import Path

import numpy as np

from mlcommon import log, metric, read_json, write_json

MODEL_NAME = "lung_sound_cnn"
LEARNING_RATE = 5e-4            # spec training_details: AdamW(lr=5e-4)


def _loaders(data: Path, batch_size: int):
    import torch
    from torch.utils.data import DataLoader, WeightedRandomSampler
    from dxai.core import SoundDataset
    from dxai.lung import labels_to_multilabel

    def load(name):
        z = np.load(data / f"{name}.npz")
        return z["X"], z["y"]

    Xtr, ytr = load("train")
    Xva, yva = load("val")
    ytr_ml, yva_ml = labels_to_multilabel(ytr), labels_to_multilabel(yva)
    # Same balancing as dxai.lung.build_lung_loaders: normal vs any adventitious sound.
    abnormal = (ytr_ml.sum(axis=1) > 0).astype(float)
    n_pos, n_neg = abnormal.sum(), len(abnormal) - abnormal.sum()
    weights = np.where(abnormal == 1, 1.0 / max(n_pos, 1), 1.0 / max(n_neg, 1))
    generator = torch.Generator().manual_seed(42)
    sampler = WeightedRandomSampler(weights, num_samples=len(ytr), replacement=True, generator=generator)
    train = DataLoader(SoundDataset(Xtr, ytr_ml, augment=True), batch_size=batch_size, sampler=sampler)
    val = DataLoader(SoundDataset(Xva, yva_ml, augment=False), batch_size=batch_size, shuffle=False)
    log(f"train {len(ytr)} (abnormal {int(n_pos)}), val {len(yva)}")
    return train, val, Xtr.shape[1:]


def train(data: Path, model_dir: Path, max_epochs: int = 120, quick: bool = False, batch_size: int = 32) -> dict:
    import random
    import torch
    import torch.nn as nn
    from dxai.core import SoundCNN, export_model, select_device, train_model
    from dxai.lung import build_lung_model_spec, lung_val_report

    random.seed(42)
    np.random.seed(42)
    torch.manual_seed(42)
    device = select_device()
    log(f"device {device}, torch {torch.__version__}")

    train_loader, val_loader, input_shape = _loaders(data, batch_size)
    model = SoundCNN(in_channels=input_shape[0], num_outputs=2).to(device)
    min_epochs, patience = (1, 2) if quick else (30, 25)
    epochs = min(max_epochs, 3) if quick else max_epochs
    train_losses, val_losses, best_epoch = train_model(
        model, train_loader, val_loader, nn.BCEWithLogitsLoss(), device, max_epochs=epochs, lr=LEARNING_RATE,
        patience=patience, min_epochs=min_epochs, val_report_fn=lung_val_report, title="Lung")
    for i, (t, v) in enumerate(zip(train_losses, val_losses), 1):
        metric("train_loss", f"{t:.5f}")
        metric("val_loss", f"{v:.5f}")
    metric("best_epoch", best_epoch)

    model_dir.mkdir(parents=True, exist_ok=True)
    spec = build_lung_model_spec(model)
    spec["release_version"] = "unreleased"   # set to the model package version when shipped (§6.3)
    dummy = torch.zeros(1, *input_shape)
    export_model(model, dummy, str(model_dir), spec, model_name=MODEL_NAME)
    (model_dir / f"{MODEL_NAME}.pt").unlink(missing_ok=True)  # TorchScript: not used by the app or evaluation

    history = {"train_loss": train_losses, "val_loss": val_losses, "best_epoch": best_epoch,
               "epochs_run": len(train_losses), "max_epochs": epochs, "min_epochs": min_epochs,
               "patience": patience, "lr": LEARNING_RATE, "batch_size": batch_size, "quick": quick,
               "torch": torch.__version__, "device": str(device)}
    write_json(model_dir / "train_history.json", history)
    for name in ("splits.json", "data_card.json"):
        if (data / name).exists():
            shutil.copy(data / name, model_dir / name)
    return history
