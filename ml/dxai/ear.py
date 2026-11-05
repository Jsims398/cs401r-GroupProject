"""Ear infection classification — Otoscope Image Datasets.

MobileNetV3-Small with transfer learning for otoscope image classification.
Part of the DxAI diagnostic toolkit.

Datasets: Chile/Figshare (880 images, 4 classes) + OCASD/Sumotosima (500 images, 5 classes).
Unified 5-class output: AOM, Cerumen, COM, Myringosclerosis, Normal.

Architecture and training are provided by image_base.py; this module handles
ear-specific data download, loading, splitting, and wraps the shared functions
with ear-specific defaults.
"""

import os
import io
import zipfile
import urllib.request

import numpy as np
from PIL import Image

import torch

from .core import DATA_ROOT
from .image_base import (
    ImageCNN, ImageDataset,
    build_image_transforms, build_image_loaders, make_val_report_fn,
    train_image_model, evaluate_image_cnn,
    plot_image_confusion_matrix, plot_image_roc_curves,
    build_image_model_spec, export_image_model, classify_image,
)


# ============================================================
# Constants
# ============================================================

CHILE_DIR = os.path.join(DATA_ROOT, 'ear_chile')
OCASD_DIR = os.path.join(DATA_ROOT, 'ear_ocasd')

CHILE_URL = 'https://ndownloader.figshare.com/files/21793293'
OCASD_URL = ('https://github.com/anas2908/Sumotosima/raw/main/'
             'Sumotosima%20Data.zip')

# Unified class labels (alphabetical for stable indexing)
EAR_CLASSES = ['AOM', 'Cerumen', 'COM', 'Myringosclerosis', 'Normal']
EAR_NUM_CLASSES = len(EAR_CLASSES)

# Map dataset-specific folder names -> unified class labels
CHILE_LABEL_MAP = {
    'chronic otitis media': 'COM',
    'earwax plug': 'Cerumen',
    'myringosclerosis': 'Myringosclerosis',
    'normal': 'Normal',
}

OCASD_LABEL_MAP = {
    'acute otitis media': 'AOM',
    'cerumen impaction': 'Cerumen',
    'chronic otitis media': 'COM',
    'myringosclerosis': 'Myringosclerosis',
    'normal': 'Normal',
}

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff'}


# ============================================================
# Model — thin subclass for type clarity and default num_classes
# ============================================================

class EarCNN(ImageCNN):
    """MobileNetV3-Small for ear classification (5 classes).

    Identical architecture to ImageCNN; subclassed so saved models
    and specs carry the 'EarCNN' name.
    """
    def __init__(self, num_classes=EAR_NUM_CLASSES, drop_clf=0.3,
                 pretrained=True):
        super().__init__(num_classes=num_classes, drop_clf=drop_clf,
                         pretrained=pretrained)


# Backward-compatible alias
EarImageDataset = ImageDataset


# ============================================================
# Data Download
# ============================================================

def download_chile_data(data_dir=CHILE_DIR):
    """Download Chile/Figshare ear dataset (880 images, 4 classes). Idempotent.

    The dataset is distributed as a RAR archive. If 'unrar' is available,
    we extract directly. Otherwise, we attempt with zipfile (Figshare
    sometimes serves as ZIP) or prompt the user to install unrar.
    """
    if os.path.isdir(data_dir) and _count_images(data_dir) > 0:
        count = _count_images(data_dir)
        print(f"Chile dataset already present at {data_dir} ({count} images)")
        return data_dir

    os.makedirs(data_dir, exist_ok=True)
    archive_path = os.path.join(data_dir, 'datos.rar')

    print("Downloading Chile/Figshare ear dataset (~10 MB)...")
    urllib.request.urlretrieve(CHILE_URL, archive_path)
    print(f"  Saved to {archive_path}")

    # Try extracting — RAR format requires 'unrar' or 'rarfile' package
    try:
        import rarfile
        with rarfile.RarFile(archive_path) as rf:
            rf.extractall(data_dir)
        print(f"  Extracted with rarfile to {data_dir}")
    except ImportError:
        # Fall back to command-line unrar
        import subprocess
        try:
            subprocess.run(['unrar', 'x', '-o+', archive_path, data_dir],
                           check=True, capture_output=True)
            print(f"  Extracted with unrar to {data_dir}")
        except (FileNotFoundError, subprocess.CalledProcessError):
            print("ERROR: Cannot extract RAR archive.")
            print("Install one of:")
            print("  pip install rarfile   (also needs unrar binary)")
            print("  brew install unrar    (macOS)")
            print("  apt install unrar     (Linux)")
            print(f"Then manually extract {archive_path} to {data_dir}")
            return data_dir

    # Flatten nested structure: Datos/Training-validation/* and Datos/Testing/*
    # into a single directory per class
    _flatten_chile_dirs(data_dir)

    count = _count_images(data_dir)
    print(f"Chile dataset ready: {count} images in {data_dir}")
    return data_dir


def download_ocasd_data(data_dir=OCASD_DIR):
    """Download OCASD/Sumotosima ear dataset (500 images, 5 classes). Idempotent.

    Downloads from GitHub as a ZIP file containing class-named subfolders.
    Only extracts .jpg/.png images (skips .npy feature files).
    """
    if os.path.isdir(data_dir) and _count_images(data_dir) > 0:
        count = _count_images(data_dir)
        print(f"OCASD dataset already present at {data_dir} ({count} images)")
        return data_dir

    os.makedirs(data_dir, exist_ok=True)

    print("Downloading OCASD/Sumotosima ear dataset (~12 MB)...")
    response = urllib.request.urlopen(OCASD_URL)
    zip_bytes = io.BytesIO(response.read())

    with zipfile.ZipFile(zip_bytes) as zf:
        for member in zf.namelist():
            # Skip directories, .npy files, and metadata
            if member.endswith('/') or not _is_image(member):
                continue

            # Extract: "Sumotosima Data/ClassName/image.jpg" -> "ClassName/image.jpg"
            parts = member.split('/')
            if len(parts) < 3:
                continue
            class_folder = parts[-2]
            filename = parts[-1]

            out_dir = os.path.join(data_dir, class_folder)
            os.makedirs(out_dir, exist_ok=True)
            out_path = os.path.join(out_dir, filename)

            with zf.open(member) as src, open(out_path, 'wb') as dst:
                dst.write(src.read())

    count = _count_images(data_dir)
    print(f"OCASD dataset ready: {count} images in {data_dir}")
    return data_dir


def _count_images(root):
    """Count image files recursively under root."""
    count = 0
    for dirpath, _, filenames in os.walk(root):
        count += sum(1 for f in filenames if _is_image(f))
    return count


def _is_image(filename):
    """Check if filename has a recognized image extension."""
    return os.path.splitext(filename.lower())[1] in IMAGE_EXTENSIONS


def _flatten_chile_dirs(data_dir):
    """Flatten Chile dataset's nested Datos/Training-validation + Testing dirs.

    Merges both splits into single class folders at data_dir level, since
    we do our own stratified split.
    """
    import shutil

    # Find the extracted root (may be "Datos" or similar)
    for candidate in ['Datos', 'datos', 'Data', 'data']:
        root = os.path.join(data_dir, candidate)
        if os.path.isdir(root):
            break
    else:
        # Already flat or different structure — check if class folders exist
        if any(os.path.isdir(os.path.join(data_dir, d))
               for d in os.listdir(data_dir)
               if d.lower() in CHILE_LABEL_MAP):
            return
        print(f"  Warning: unexpected Chile directory structure in {data_dir}")
        return

    # Merge Training-validation and Testing subfolders
    for split_dir in os.listdir(root):
        split_path = os.path.join(root, split_dir)
        if not os.path.isdir(split_path):
            continue
        for class_dir in os.listdir(split_path):
            src = os.path.join(split_path, class_dir)
            if not os.path.isdir(src):
                continue
            dst = os.path.join(data_dir, class_dir)
            os.makedirs(dst, exist_ok=True)
            for f in os.listdir(src):
                if _is_image(f):
                    shutil.move(os.path.join(src, f), os.path.join(dst, f))

    # Clean up nested directory
    shutil.rmtree(root)


# ============================================================
# Data Verification & Loading
# ============================================================

def verify_ear_data(chile_dir=CHILE_DIR, ocasd_dir=OCASD_DIR):
    """Check that ear datasets exist locally and print a summary.

    Returns True if at least one dataset is present.
    """
    found = False

    for name, path, label_map in [
        ('Chile/Figshare', chile_dir, CHILE_LABEL_MAP),
        ('OCASD/Sumotosima', ocasd_dir, OCASD_LABEL_MAP),
    ]:
        if not os.path.isdir(path):
            print(f"{name}: NOT FOUND at {path}")
            continue

        total = 0
        for d in sorted(os.listdir(path)):
            dpath = os.path.join(path, d)
            if os.path.isdir(dpath):
                n = sum(1 for f in os.listdir(dpath) if _is_image(f))
                unified = label_map.get(d.lower(), '???')
                print(f"  {name}/{d}: {n} images -> {unified}")
                total += n

        if total > 0:
            print(f"  {name} total: {total} images")
            found = True
        else:
            print(f"  {name}: no images found in {path}")

    return found


def scan_image_folder(root_dir, label_map, source_name):
    """Scan a dataset directory organized as root/class_name/image.*.

    Maps subfolder names through label_map (case-insensitive) to get
    unified EAR_CLASSES labels. Skips unrecognized subfolders with a warning.

    Returns: list of (image_path, unified_label_str, source_name)
    """
    entries = []
    if not os.path.isdir(root_dir):
        return entries

    for d in sorted(os.listdir(root_dir)):
        dpath = os.path.join(root_dir, d)
        if not os.path.isdir(dpath):
            continue

        unified = label_map.get(d.lower())
        if unified is None:
            print(f"  Warning: unrecognized folder '{d}' in {root_dir}, skipping")
            continue

        for f in sorted(os.listdir(dpath)):
            if _is_image(f):
                entries.append((os.path.join(dpath, f), unified, source_name))

    return entries


def load_ear_data(chile_dir=CHILE_DIR, ocasd_dir=OCASD_DIR):
    """Load and unify both ear datasets into a single collection.

    Scans both dataset directories, maps class names to EAR_CLASSES,
    and returns arrays suitable for splitting and training.

    Returns: (image_paths, labels, sources)
        image_paths: list of str (absolute paths)
        labels: np.ndarray of int64 (0-4, index into EAR_CLASSES)
        sources: list of str ('chile' or 'ocasd')
    """
    class_to_idx = {c: i for i, c in enumerate(EAR_CLASSES)}

    entries = []
    entries += scan_image_folder(chile_dir, CHILE_LABEL_MAP, 'chile')
    entries += scan_image_folder(ocasd_dir, OCASD_LABEL_MAP, 'ocasd')

    if not entries:
        raise FileNotFoundError(
            f"No ear images found. Download with download_chile_data() "
            f"and/or download_ocasd_data().")

    image_paths = [e[0] for e in entries]
    labels = np.array([class_to_idx[e[1]] for e in entries], dtype=np.int64)
    sources = [e[2] for e in entries]

    # Print summary
    print(f"Loaded {len(labels)} ear images across {len(EAR_CLASSES)} classes:")
    for i, cls in enumerate(EAR_CLASSES):
        n = (labels == i).sum()
        src_counts = {}
        for j, s in enumerate(sources):
            if labels[j] == i:
                src_counts[s] = src_counts.get(s, 0) + 1
        detail = ', '.join(f'{k}={v}' for k, v in sorted(src_counts.items()))
        print(f"  {cls}: {n} ({detail})")

    return image_paths, labels, sources


# ============================================================
# Stratified Split
# ============================================================

def ear_stratified_split(labels, sources, train_ratio=0.70, val_ratio=0.15,
                          seed=42):
    """Stratified split by (class, source) to balance both axes.

    Ensures each class and dataset source is proportionally represented
    in train/val/test. Since these are independent images (not serial
    from the same patient), image-level stratification is appropriate.

    Returns: (train_idx, val_idx, test_idx) as np.ndarrays
    """
    rng = np.random.RandomState(seed)

    # Group indices by (class, source) compound key
    groups = {}
    for i, (label, source) in enumerate(zip(labels, sources)):
        key = (int(label), source)
        groups.setdefault(key, []).append(i)

    train_idx, val_idx, test_idx = [], [], []

    for key in sorted(groups.keys()):
        indices = np.array(groups[key])
        rng.shuffle(indices)
        n = len(indices)
        n_train = max(1, int(n * train_ratio))
        n_val = max(1, int(n * val_ratio))

        train_idx.extend(indices[:n_train])
        val_idx.extend(indices[n_train:n_train + n_val])
        test_idx.extend(indices[n_train + n_val:])

    return (np.array(train_idx, dtype=np.int64),
            np.array(val_idx, dtype=np.int64),
            np.array(test_idx, dtype=np.int64))


# ============================================================
# Wrappers — delegate to image_base with ear-specific defaults
# ============================================================

def build_ear_transforms(image_size=224, augment=False):
    """Build ear image transforms. Rotation=30 for otoscope variation."""
    return build_image_transforms(image_size=image_size, augment=augment,
                                  rotation=30)


def build_ear_loaders(image_paths, labels, sources, train_idx, val_idx,
                       batch_size=32, num_workers=2):
    """Build DataLoaders with WeightedRandomSampler for ear training."""
    return build_image_loaders(
        image_paths, labels, train_idx, val_idx,
        num_classes=EAR_NUM_CLASSES, rotation=30,
        batch_size=batch_size, num_workers=num_workers,
        class_names=EAR_CLASSES)


def ear_val_report(model, val_loader, device):
    """Per-class accuracy report for epoch logging."""
    fn = make_val_report_fn(EAR_CLASSES, EAR_NUM_CLASSES)
    return fn(model, val_loader, device)


def train_ear_model(train_loader, val_loader, device,
                     max_epochs=60, lr_head=1e-3, lr_finetune=1e-4,
                     freeze_epochs=5, patience=15, min_epochs=10,
                     num_classes=EAR_NUM_CLASSES, quick=False):
    """Two-phase transfer learning for ear classification.

    See image_base.train_image_model() for full documentation.
    """
    return train_image_model(
        train_loader, val_loader, device,
        classes=EAR_CLASSES, num_classes=num_classes,
        max_epochs=max_epochs, lr_head=lr_head, lr_finetune=lr_finetune,
        freeze_epochs=freeze_epochs, patience=patience, min_epochs=min_epochs,
        quick=quick, title_prefix='Ear CNN')


def evaluate_ear_cnn(model, device, image_paths, labels, test_idx):
    """Evaluate ear CNN on the test set."""
    return evaluate_image_cnn(
        model, device, image_paths, labels, test_idx,
        classes=EAR_CLASSES, num_classes=EAR_NUM_CLASSES,
        title_prefix='Ear CNN')


def plot_ear_confusion_matrix(cm, accuracy):
    """Plot ear classification confusion matrix."""
    plot_image_confusion_matrix(
        cm, accuracy, EAR_CLASSES, EAR_NUM_CLASSES,
        title_prefix='Ear CNN')


def plot_ear_roc_curves(all_probs, true_classes):
    """Plot ear classification ROC curves."""
    plot_image_roc_curves(
        all_probs, true_classes, EAR_CLASSES, EAR_NUM_CLASSES,
        title_prefix='Ear CNN')


def build_ear_model_spec(model):
    """Build model spec for ear CNN export."""
    return build_image_model_spec(
        model, 'EarCNN', EAR_CLASSES, EAR_NUM_CLASSES)


def export_ear_model(model, export_dir='exported_ear_model',
                      model_name='ear_cnn'):
    """Export trained ear model for mobile deployment."""
    return export_image_model(
        model, export_dir, model_name, EAR_CLASSES, EAR_NUM_CLASSES)


def classify_ear_image(image_path, model, device):
    """Classify a single otoscope image.

    Returns: (predicted_class_name, class_probabilities_dict)
    """
    return classify_image(
        image_path, model, device, EAR_CLASSES, EAR_NUM_CLASSES)
