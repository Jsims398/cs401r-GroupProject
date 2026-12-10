"""Shared image classifier infrastructure — MobileNetV3-Small transfer learning.

Provides the common model architecture, dataset, transforms, training loop,
evaluation, and export logic used by both ear.py and skin.py (and any future
image-based diagnostic modules).

Modality-specific modules (ear.py, skin.py) define their own constants,
data download/loading, and splitting logic, then delegate to the functions
here for model construction, training, evaluation, and export.
"""

import os

import numpy as np
from PIL import Image

import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader, WeightedRandomSampler

import torchvision.transforms as T
import torchvision.models as models


# ImageNet normalization — required for pretrained MobileNetV3
IMAGENET_MEAN = [0.485, 0.456, 0.406]
IMAGENET_STD = [0.229, 0.224, 0.225]


# ============================================================
# Model
# ============================================================

class ImageCNN(nn.Module):
    """MobileNetV3-Small with transfer learning for image classification.

    Architecture:
        MobileNetV3-Small features (pretrained on ImageNet, ~1.5M params)
        -> AdaptiveAvgPool2d(1)
        -> Linear(576, 256) -> Hardswish -> Dropout -> Linear(256, num_classes)

    Total: ~2.5M params. Exported model is ~1.5 MB (TorchScript).

    The feature extractor can be frozen for initial training epochs,
    then unfrozen for full fine-tuning at a lower learning rate.
    """

    def __init__(self, num_classes, drop_clf=0.3, pretrained=True):
        super().__init__()

        # DXAI_PRETRAINED_PATH: a local copy of the ImageNet weights (torchvision's
        # mobilenet_v3_small-047dcff4.pth), so training jobs need no internet (C3).
        local_weights = os.environ.get('DXAI_PRETRAINED_PATH') if pretrained else None
        weights = 'IMAGENET1K_V1' if pretrained and not local_weights else None
        backbone = models.mobilenet_v3_small(weights=weights)
        if local_weights:
            backbone.load_state_dict(torch.load(local_weights, map_location='cpu'))

        self.features = backbone.features
        self.avgpool = backbone.avgpool

        # MobileNetV3-Small last conv outputs 576 channels
        self.classifier = nn.Sequential(
            nn.Linear(576, 256),
            nn.Hardswish(inplace=True),
            nn.Dropout(p=drop_clf),
            nn.Linear(256, num_classes),
        )

    def forward(self, x):
        x = self.features(x)
        x = self.avgpool(x)
        x = torch.flatten(x, 1)
        x = self.classifier(x)
        return x

    def freeze_features(self):
        """Freeze feature extractor for head-only training."""
        for p in self.features.parameters():
            p.requires_grad = False

    def unfreeze_features(self):
        """Unfreeze feature extractor for full fine-tuning."""
        for p in self.features.parameters():
            p.requires_grad = True


# ============================================================
# Dataset & Transforms
# ============================================================

class ImageDataset(Dataset):
    """PyTorch dataset for image classification.

    Loads images from disk on-the-fly and applies the given transform.
    Handles corrupt/unreadable images by returning a zero tensor with
    a warning, so training doesn't crash on a single bad file.
    """

    def __init__(self, image_paths, labels, transform=None, image_size=224):
        self.image_paths = image_paths
        self.labels = labels
        self.transform = transform
        self.image_size = image_size

    def __len__(self):
        return len(self.image_paths)

    def __getitem__(self, idx):
        path = self.image_paths[idx]
        label = self.labels[idx]

        try:
            img = Image.open(path).convert('RGB')
        except Exception:
            print(f"  Warning: could not load {path}")
            img = Image.new('RGB', (self.image_size, self.image_size))

        if self.transform is not None:
            img = self.transform(img)

        return img, torch.tensor(label, dtype=torch.long)


def build_image_transforms(image_size=224, mean=None, std=None,
                           augment=False, rotation=30):
    """Build image preprocessing pipeline.

    Args:
        image_size: Target crop size (default 224 for MobileNetV3).
        mean: Per-channel normalization mean (default ImageNet).
        std: Per-channel normalization std (default ImageNet).
        augment: If True, apply training augmentations.
        rotation: Max rotation degrees for augmentation.

    Training augmentations:
        RandomResizedCrop, horizontal + vertical flip, rotation, ColorJitter.
    Inference:
        Resize(256) -> CenterCrop -> Normalize.
    """
    if mean is None:
        mean = IMAGENET_MEAN
    if std is None:
        std = IMAGENET_STD

    if augment:
        return T.Compose([
            T.RandomResizedCrop(image_size, scale=(0.8, 1.0)),
            T.RandomHorizontalFlip(),
            T.RandomVerticalFlip(),
            T.RandomRotation(rotation),
            T.ColorJitter(brightness=0.3, contrast=0.3, saturation=0.2,
                          hue=0.05),
            T.ToTensor(),
            T.Normalize(mean=mean, std=std),
        ])
    else:
        return T.Compose([
            T.Resize(256),
            T.CenterCrop(image_size),
            T.ToTensor(),
            T.Normalize(mean=mean, std=std),
        ])


# ============================================================
# Data Loading
# ============================================================

def build_image_loaders(image_paths, labels, train_idx, val_idx,
                        num_classes, image_size=224, mean=None, std=None,
                        rotation=30, batch_size=32, num_workers=2,
                        class_names=None):
    """Build DataLoaders with WeightedRandomSampler for balanced training.

    Args:
        image_paths: List of image file paths.
        labels: np.ndarray of integer class labels.
        train_idx: Indices for training set.
        val_idx: Indices for validation set.
        num_classes: Number of classes.
        image_size: Target image size.
        mean/std: Normalization parameters.
        rotation: Max rotation for augmentation.
        batch_size: Batch size for both loaders.
        num_workers: DataLoader workers.
        class_names: Optional list of class names for printing.

    Returns: (train_loader, val_loader)
    """
    train_paths = [image_paths[i] for i in train_idx]
    train_labels = labels[train_idx]
    val_paths = [image_paths[i] for i in val_idx]
    val_labels = labels[val_idx]

    train_transform = build_image_transforms(
        image_size, mean, std, augment=True, rotation=rotation)
    val_transform = build_image_transforms(
        image_size, mean, std, augment=False)

    train_ds = ImageDataset(train_paths, train_labels, train_transform,
                            image_size)
    val_ds = ImageDataset(val_paths, val_labels, val_transform, image_size)

    # Inverse-frequency class balancing
    class_counts = np.bincount(train_labels, minlength=num_classes)
    class_weights = 1.0 / np.maximum(class_counts, 1).astype(np.float64)
    sample_weights = class_weights[train_labels]

    sampler = WeightedRandomSampler(
        sample_weights, num_samples=len(train_ds), replacement=True)

    train_loader = DataLoader(train_ds, batch_size=batch_size, sampler=sampler,
                              num_workers=num_workers, pin_memory=True)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False,
                            num_workers=num_workers, pin_memory=True)

    names = class_names or [str(i) for i in range(num_classes)]
    print(f"Train: {len(train_ds)} images, Val: {len(val_ds)} images")
    print(f"Class balance (train): "
          + ', '.join(f'{names[i]}={class_counts[i]}'
                      for i in range(num_classes)))

    return train_loader, val_loader


# ============================================================
# Training
# ============================================================

def make_val_report_fn(classes, num_classes):
    """Create a per-class accuracy reporter for epoch logging.

    Returns a callable matching the val_report_fn signature
    expected by core.train_model().
    """
    def _report(model, val_loader, device):
        model.eval()
        correct = np.zeros(num_classes)
        total = np.zeros(num_classes)

        with torch.no_grad():
            for X_batch, y_batch in val_loader:
                preds = model(X_batch.to(device)).argmax(dim=1).cpu().numpy()
                true = y_batch.numpy()
                for c in range(num_classes):
                    mask = true == c
                    total[c] += mask.sum()
                    correct[c] += (preds[mask] == c).sum()

        parts = []
        for c in range(num_classes):
            acc = correct[c] / max(total[c], 1) * 100
            parts.append(f'{classes[c]}={acc:.0f}%')
        overall = correct.sum() / max(total.sum(), 1) * 100
        return f"acc={overall:.0f}%  " + '  '.join(parts)

    return _report


def train_image_model(train_loader, val_loader, device,
                      classes, num_classes,
                      max_epochs=60, lr_head=1e-3, lr_finetune=1e-4,
                      freeze_epochs=5, patience=15, min_epochs=10,
                      quick=False, title_prefix='Image CNN'):
    """Two-phase transfer learning: frozen features, then full fine-tuning.

    Phase 1 (freeze_epochs): only the classifier head trains at lr_head.
    Phase 2 (remaining epochs): all layers train at lr_finetune.
    Uses CrossEntropyLoss with the shared ImageCNN architecture.

    Args:
        train_loader/val_loader: DataLoaders from build_image_loaders().
        device: torch device.
        classes: List of class name strings.
        num_classes: Number of output classes.
        max_epochs: Total maximum epochs (both phases combined).
        lr_head: Learning rate for phase 1 (head only).
        lr_finetune: Learning rate for phase 2 (full network).
        freeze_epochs: Number of epochs for phase 1.
        patience: Early stopping patience for phase 2.
        min_epochs: Minimum epochs before early stopping in phase 2.
        quick: If True, reduce epochs for faster iteration.
        title_prefix: Label for loss curve plots.

    Returns: (model, train_losses, val_losses, best_epoch)
    """
    if quick:
        freeze_epochs = min(freeze_epochs, 2)
        max_epochs = min(max_epochs, 15)
        patience = min(patience, 5)
        min_epochs = min(min_epochs, 5)

    from .core import train_model, plot_loss_curves

    model = ImageCNN(num_classes=num_classes).to(device)
    criterion = nn.CrossEntropyLoss()
    val_report_fn = make_val_report_fn(classes, num_classes)

    # --- Phase 1: train classifier head only ---
    model.freeze_features()
    print(f"Phase 1: Training classifier head ({freeze_epochs} epochs, "
          f"lr={lr_head})")

    train_losses_1, val_losses_1, _ = train_model(
        model, train_loader, val_loader, criterion, device,
        max_epochs=freeze_epochs, lr=lr_head, patience=freeze_epochs + 1,
        min_epochs=freeze_epochs,
        val_report_fn=val_report_fn,
        title=f'{title_prefix} Phase 1 (Head Only)',
    )

    # --- Phase 2: fine-tune entire network ---
    model.unfreeze_features()
    print(f"\nPhase 2: Fine-tuning all layers ({max_epochs - freeze_epochs} "
          f"epochs, lr={lr_finetune})")

    train_losses_2, val_losses_2, best_epoch_2 = train_model(
        model, train_loader, val_loader, criterion, device,
        max_epochs=max_epochs - freeze_epochs, lr=lr_finetune,
        patience=patience, min_epochs=min_epochs,
        val_report_fn=val_report_fn,
        title=f'{title_prefix} Phase 2 (Full Fine-tuning)',
    )

    # Combine loss histories
    train_losses = train_losses_1 + train_losses_2
    val_losses = val_losses_1 + val_losses_2
    best_epoch = freeze_epochs + best_epoch_2

    plot_loss_curves(train_losses, val_losses, best_epoch,
                     min_epochs=freeze_epochs,
                     title=f'{title_prefix} Training Progress (Both Phases)')

    return model, train_losses, val_losses, best_epoch


# ============================================================
# Evaluation
# ============================================================

def evaluate_image_cnn(model, device, image_paths, labels, test_idx,
                       classes, num_classes, image_size=224,
                       mean=None, std=None, title_prefix='Image CNN'):
    """Evaluate an image CNN on a test set.

    Prints per-class precision/recall/F1 and overall accuracy.

    Returns: (all_probs, pred_classes, true_classes, confusion_matrix)
    """
    test_paths = [image_paths[i] for i in test_idx]
    test_labels = labels[test_idx]
    test_transform = build_image_transforms(image_size, mean, std, augment=False)
    test_ds = ImageDataset(test_paths, test_labels, test_transform, image_size)
    test_loader = DataLoader(test_ds, batch_size=64, shuffle=False,
                             num_workers=2, pin_memory=True)

    model.eval()
    all_probs, all_true = [], []

    with torch.no_grad():
        for X_batch, y_batch in test_loader:
            logits = model(X_batch.to(device))
            probs = torch.softmax(logits, dim=1).cpu().numpy()
            all_probs.extend(probs)
            all_true.extend(y_batch.numpy())

    all_probs = np.array(all_probs)
    true_classes = np.array(all_true)
    pred_classes = all_probs.argmax(axis=1)

    # Confusion matrix
    cm = np.zeros((num_classes, num_classes), dtype=int)
    for t, p in zip(true_classes, pred_classes):
        cm[t, p] += 1

    accuracy = (pred_classes == true_classes).mean() * 100

    print(f"{'=' * 60}")
    print(f"{title_prefix} — Test Set Results ({len(true_classes)} images)")
    print(f"{'=' * 60}")
    print(f"Overall Accuracy: {accuracy:.1f}%\n")

    print(f"{'Class':<20} {'Prec':>8} {'Recall':>8} {'F1':>8} {'N':>6}")
    print(f"{'-' * 50}")
    for c in range(num_classes):
        tp = cm[c, c]
        fp = cm[:, c].sum() - tp
        fn = cm[c, :].sum() - tp
        prec = tp / max(tp + fp, 1)
        recall = tp / max(tp + fn, 1)
        f1 = 2 * prec * recall / max(prec + recall, 1e-9)
        support = cm[c, :].sum()
        print(f"{classes[c]:<20} {prec:>8.3f} {recall:>8.3f} "
              f"{f1:>8.3f} {support:>6d}")

    return all_probs, pred_classes, true_classes, cm


def plot_image_confusion_matrix(cm, accuracy, classes, num_classes,
                                title_prefix='Image CNN'):
    """Plot an NxN confusion matrix heatmap."""
    import matplotlib.pyplot as plt

    # Scale figure to number of classes
    size = max(7, num_classes + 2)
    fig, ax = plt.subplots(figsize=(size, size - 1))
    im = ax.imshow(cm, interpolation='nearest', cmap='Blues')
    ax.figure.colorbar(im, ax=ax)
    ax.set(xticks=range(num_classes),
           yticks=range(num_classes),
           xticklabels=classes,
           yticklabels=classes,
           ylabel='True label',
           xlabel='Predicted label',
           title=f'{title_prefix} — Confusion Matrix (Acc: {accuracy:.1f}%)')

    thresh = cm.max() / 2
    fontsize = max(10, 16 - num_classes)
    for i in range(num_classes):
        for j in range(num_classes):
            ax.text(j, i, f"{cm[i, j]}", ha='center', va='center',
                    color='white' if cm[i, j] > thresh else 'black',
                    fontsize=fontsize)

    plt.tight_layout()
    plt.show()


# 10 distinct colors for ROC curves (supports up to 10 classes)
_ROC_COLORS = [
    '#e74c3c', '#f39c12', '#3498db', '#2ecc71', '#9b59b6',
    '#1abc9c', '#e67e22', '#34495e', '#e91e63', '#00bcd4',
]


def plot_image_roc_curves(all_probs, true_classes, classes, num_classes,
                          title_prefix='Image CNN'):
    """Plot per-class ROC curves (one-vs-rest) with AUC values."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(8, 7))

    for c in range(num_classes):
        y_true = (true_classes == c).astype(int)
        y_score = all_probs[:, c]

        # Vectorized ROC computation
        thresholds = np.linspace(1.0, 0.0, 500)
        preds = (y_score[np.newaxis, :] >= thresholds[:, np.newaxis]).astype(int)
        n_pos = y_true.sum()
        n_neg = len(y_true) - n_pos
        tpr = (preds * y_true[np.newaxis, :]).sum(axis=1) / max(n_pos, 1)
        fpr = (preds * (1 - y_true)[np.newaxis, :]).sum(axis=1) / max(n_neg, 1)

        auc = np.trapezoid(tpr, fpr)
        color = _ROC_COLORS[c % len(_ROC_COLORS)]
        ax.plot(fpr, tpr, color=color, lw=2,
                label=f'{classes[c]} (AUC={auc:.3f})')

    ax.plot([0, 1], [0, 1], 'k--', alpha=0.3)
    ax.set_xlabel('False Positive Rate')
    ax.set_ylabel('True Positive Rate')
    ax.set_title(f'{title_prefix} — Per-Class ROC Curves (One-vs-Rest)')
    ax.legend(loc='lower right')
    ax.grid(alpha=0.3)
    plt.tight_layout()
    plt.show()


# ============================================================
# Export
# ============================================================

def build_image_model_spec(model, model_name, classes, num_classes,
                           image_size=224, mean=None, std=None,
                           class_names=None):
    """Build a model_spec dict for image CNN export.

    The spec fully describes the architecture, preprocessing, and inference
    parameters so a mobile app can reconstruct the model from JSON alone.

    Args:
        model: Trained ImageCNN instance.
        model_name: Name string for the spec (e.g. 'EarCNN', 'SkinCNN').
        classes: List of class label strings.
        num_classes: Number of classes.
        image_size: Input image size.
        mean/std: Normalization parameters.
        class_names: Optional dict mapping class labels to full names.
    """
    if mean is None:
        mean = IMAGENET_MEAN
    if std is None:
        std = IMAGENET_STD

    total_params = sum(p.numel() for p in model.parameters())
    spec = {
        "model_name": model_name,
        "version": "1.0",
        "task": "multiclass_classification",
        "classes": classes,
        "num_classes": num_classes,
        "class_encoding": {c: i for i, c in enumerate(classes)},
        "image_preprocessing": {
            "input_type": "RGB_image",
            "input_shape": [3, image_size, image_size],
            "resize": 256,
            "center_crop": image_size,
            "normalization": {
                "mean": mean,
                "std": std,
                "source": "ImageNet",
            },
            "pixel_range": "[0, 1] after ToTensor, then normalized",
        },
        "architecture": {
            "backbone": "MobileNetV3-Small",
            "pretrained": "ImageNet (IMAGENET1K_V1)",
            "classifier": "Linear(576,256) -> Hardswish -> Dropout(0.3) -> "
                           "Linear(256, num_classes)",
            "total_parameters": total_params,
        },
        "inference": {
            "output_type": "logits",
            "activation": "softmax",
            "decision": "argmax of softmax probabilities",
        },
    }
    if class_names:
        spec["class_names"] = class_names
    return spec


def export_image_model(model, export_dir, model_name, classes, num_classes,
                       image_size=224, mean=None, std=None, class_names=None):
    """Export a trained image model for mobile deployment.

    Produces TorchScript, ONNX, weights, and spec JSON files.
    """
    from .core import export_model

    model_spec = build_image_model_spec(
        model, model_name, classes, num_classes,
        image_size, mean, std, class_names)
    dummy_input = torch.randn(1, 3, image_size, image_size)

    return export_model(
        model, dummy_input, export_dir, model_spec,
        model_name=model_name.lower(),
        input_names=['image'],
        output_names=['class_logits'],
    )


# ============================================================
# Single-Image Inference
# ============================================================

def classify_image(image_path, model, device, classes, num_classes,
                   image_size=224, mean=None, std=None):
    """Classify a single image.

    Returns: (predicted_class_name, class_probabilities_dict)
    """
    transform = build_image_transforms(image_size, mean, std, augment=False)
    img = Image.open(image_path).convert('RGB')
    tensor = transform(img).unsqueeze(0).to(device)

    model.eval()
    with torch.no_grad():
        logits = model(tensor)
        probs = torch.softmax(logits, dim=1).cpu().numpy()[0]

    pred_idx = probs.argmax()
    prob_dict = {classes[i]: float(probs[i]) for i in range(num_classes)}

    return classes[pred_idx], prob_dict
