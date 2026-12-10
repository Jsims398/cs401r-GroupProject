"""Train step for heart: the library's 3-head SoundCNN, masked loss, sampler and training loop.

Hyperparameters follow baseline-1's spec (training_details): AdamW lr 1e-3, MaskedBCEWithLogitsLoss
with pos_weight [1, 1, 8], WeightedRandomSampler on audible_abnormal.

Writes into model_dir (becomes model.tar.gz):
  heart_sound_cnn.onnx            input "spectrogram" [B,2,64,157], output "logits" [B,3] (as the app's)
  heart_sound_cnn_spec.json       release_version "unreleased" until shipped (§6.3)
  heart_sound_cnn_weights.pth     for the ONNX/PyTorch parity check
  train_history.json, splits.json, data_card.json
"""
import shutil
from pathlib import Path

import numpy as np

from mlcommon import log, metric, write_json

MODEL_NAME = "heart_sound_cnn"
LEARNING_RATE = 1e-3
POS_WEIGHT = [1.0, 1.0, 8.0]


def train(data: Path, model_dir: Path, max_epochs: int = 120, quick: bool = False, batch_size: int = 32,
          **_) -> dict:
    import random
    import torch
    from dxai import heart as H
    from dxai.core import SoundCNN, export_model, select_device, train_model

    random.seed(42)
    np.random.seed(42)
    torch.manual_seed(42)
    device = select_device()
    log(f"device {device}, torch {torch.__version__}")

    tr, va = np.load(data / "train.npz"), np.load(data / "val.npz")
    X = np.concatenate([tr["X"], va["X"]])
    y = np.concatenate([tr["y"], va["y"]])
    mask = np.concatenate([tr["mask"], va["mask"]])
    train_idx, val_idx = np.arange(len(tr["y"])), np.arange(len(tr["y"]), len(y))
    train_loader, val_loader = H.build_heart_loaders(X, y, mask, train_idx, val_idx, batch_size=batch_size)

    model = SoundCNN(in_channels=X.shape[1], num_outputs=H.HEART_NUM_OUTPUTS).to(device)
    criterion = H.MaskedBCEWithLogitsLoss(pos_weight=POS_WEIGHT).to(device)
    min_epochs, patience = (1, 2) if quick else (30, 25)
    epochs = min(max_epochs, 3) if quick else max_epochs
    train_losses, val_losses, best_epoch = train_model(
        model, train_loader, val_loader, criterion, device, max_epochs=epochs, lr=LEARNING_RATE,
        patience=patience, min_epochs=min_epochs, val_report_fn=H.heart_val_report, title="Heart")
    for t, v in zip(train_losses, val_losses):
        metric("train_loss", f"{t:.5f}")
        metric("val_loss", f"{v:.5f}")
    metric("best_epoch", best_epoch)

    model_dir.mkdir(parents=True, exist_ok=True)
    spec = H.build_heart_model_spec(model)
    spec["release_version"] = "unreleased"
    export_model(model, torch.zeros(1, *X.shape[1:]), str(model_dir), spec, model_name=MODEL_NAME,
                 output_names=["logits"])
    (model_dir / f"{MODEL_NAME}.pt").unlink(missing_ok=True)

    history = {"train_loss": train_losses, "val_loss": val_losses, "best_epoch": best_epoch,
               "epochs_run": len(train_losses), "max_epochs": epochs, "min_epochs": min_epochs,
               "patience": patience, "lr": LEARNING_RATE, "pos_weight": POS_WEIGHT, "batch_size": batch_size,
               "quick": quick, "torch": torch.__version__, "device": str(device)}
    write_json(model_dir / "train_history.json", history)
    for name in ("splits.json", "data_card.json"):
        if (data / name).exists():
            shutil.copy(data / name, model_dir / name)
    return history
