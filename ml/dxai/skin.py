"""Skin lesion classification — HAM10000 Dermoscopy Dataset.

MobileNetV3-Small with transfer learning for dermoscopy image classification.
Part of the DxAI diagnostic toolkit.

Dataset: HAM10000 (10,015 images, 7 classes) from Harvard Dataverse.
Classes: AKIEC, BCC, BKL, DF, MEL, NV, VASC

Architecture and training are provided by image_base.py; this module handles
skin-specific data download, loading, splitting, and wraps the shared functions
with skin-specific defaults.
"""

import os
import csv
import zipfile
import urllib.request

import numpy as np

import torch
from .core import DATA_ROOT, MODEL_ROOT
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

SKIN_DIR = os.path.join(DATA_ROOT, 'ham10000')

# Harvard Dataverse direct-access file URLs (doi:10.7910/DVN/DBW86T)
SKIN_METADATA_URL = (
    'https://dataverse.harvard.edu/api/access/datafile/3172585')
SKIN_IMAGES_PART1_URL = (
    'https://dataverse.harvard.edu/api/access/datafile/3172582')
SKIN_IMAGES_PART2_URL = (
    'https://dataverse.harvard.edu/api/access/datafile/3172584')

# 7 diagnostic classes (alphabetical for stable indexing)
SKIN_CLASSES = ['AKIEC', 'BCC', 'BKL', 'DF', 'MEL', 'NV', 'VASC']
SKIN_NUM_CLASSES = len(SKIN_CLASSES)

SKIN_CLASS_NAMES = {
    'AKIEC': 'Actinic Keratosis',
    'BCC': 'Basal Cell Carcinoma',
    'BKL': 'Benign Keratosis',
    'DF': 'Dermatofibroma',
    'MEL': 'Melanoma',
    'NV': 'Melanocytic Nevus',
    'VASC': 'Vascular Lesion',
}

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff'}


# ============================================================
# Model — thin subclass for type clarity and default num_classes
# ============================================================

class SkinCNN(ImageCNN):
    """MobileNetV3-Small for skin classification (7 classes).

    Identical architecture to ImageCNN; subclassed so saved models
    and specs carry the 'SkinCNN' name.
    """
    def __init__(self, num_classes=SKIN_NUM_CLASSES, drop_clf=0.3,
                 pretrained=True):
        super().__init__(num_classes=num_classes, drop_clf=drop_clf,
                         pretrained=pretrained)


# Backward-compatible alias
SkinImageDataset = ImageDataset


# ============================================================
# Data Download
# ============================================================

def download_skin_data(data_dir=SKIN_DIR):
    """Download HAM10000 dataset from Harvard Dataverse (~2.7 GB). Idempotent.

    Downloads metadata CSV and two image ZIP files, then extracts images
    into data_dir/images/. ZIPs are deleted after successful extraction.

    If download fails (network issues, changed URLs), prints instructions
    for manual download from Harvard Dataverse or Kaggle.
    """
    images_dir = os.path.join(data_dir, 'images')
    metadata_path = os.path.join(data_dir, 'HAM10000_metadata.csv')

    # Check if already present (images may be in images/ or part_1/part_2/)
    existing_dirs = _find_image_dirs(data_dir) if os.path.isdir(data_dir) else []
    existing_count = sum(_count_images(d) for d in existing_dirs)
    if os.path.isfile(metadata_path) and existing_count >= 9000:
        print(f"HAM10000 dataset already present at {data_dir} "
              f"({existing_count} images)")
        return data_dir

    os.makedirs(images_dir, exist_ok=True)

    # --- Download metadata ---
    if not os.path.isfile(metadata_path):
        print("Downloading HAM10000 metadata...")
        ok = _download_with_progress(
            SKIN_METADATA_URL, metadata_path, 'metadata CSV')
        if ok:
            # Harvard Dataverse may serve tab-separated — convert to CSV
            _ensure_csv_format(metadata_path)
        else:
            _print_manual_instructions(data_dir)
            return data_dir

    # --- Download and extract image ZIPs ---
    for url, name in [(SKIN_IMAGES_PART1_URL, 'images_part_1'),
                      (SKIN_IMAGES_PART2_URL, 'images_part_2')]:
        zip_path = os.path.join(data_dir, f'HAM10000_{name}.zip')

        if not os.path.isfile(zip_path):
            print(f"Downloading HAM10000 {name} (~1.3 GB)...")
            ok = _download_with_progress(url, zip_path, name)
            if not ok:
                _print_manual_instructions(data_dir)
                return data_dir

        # Extract
        print(f"Extracting {name}...")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                for member in zf.namelist():
                    if member.endswith('/') or not _is_image(member):
                        continue
                    filename = os.path.basename(member)
                    out_path = os.path.join(images_dir, filename)
                    if not os.path.isfile(out_path):
                        with zf.open(member) as src, \
                                open(out_path, 'wb') as dst:
                            dst.write(src.read())
            # Remove ZIP after successful extraction
            os.remove(zip_path)
        except (zipfile.BadZipFile, OSError) as e:
            print(f"ERROR extracting {zip_path}: {e}")
            _print_manual_instructions(data_dir)
            return data_dir

    count = _count_images(images_dir)
    print(f"HAM10000 dataset ready: {count} images in {images_dir}")
    return data_dir


def _download_with_progress(url, dest_path, description):
    """Download a file with progress reporting. Returns True on success."""
    try:
        response = urllib.request.urlopen(url)
        total = int(response.headers.get('Content-Length', 0))
        downloaded = 0
        chunk_size = 64 * 1024

        with open(dest_path, 'wb') as f:
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if total > 0:
                    pct = downloaded * 100 // total
                    mb = downloaded // (1024 * 1024)
                    total_mb = total // (1024 * 1024)
                    print(f"\r  {description}: {pct}% ({mb}/{total_mb} MB)",
                          end='', flush=True)
        print()  # newline after progress
        return True
    except Exception as e:
        print(f"\n  Download failed: {e}")
        if os.path.isfile(dest_path):
            os.remove(dest_path)
        return False


def _ensure_csv_format(path):
    """Convert tab-separated Harvard Dataverse .tab file to CSV if needed."""
    with open(path, 'r') as f:
        first_line = f.readline()

    if '\t' in first_line and ',' not in first_line:
        with open(path, 'r') as f:
            content = f.read()
        with open(path, 'w', newline='') as f:
            for line in content.strip().split('\n'):
                f.write(','.join(line.split('\t')) + '\n')


def _print_manual_instructions(data_dir):
    """Print manual download instructions for HAM10000."""
    print("\nAutomatic download failed. To download manually:")
    print("  Option 1: Harvard Dataverse")
    print("    https://dataverse.harvard.edu/dataset.xhtml?"
          "persistentId=doi:10.7910/DVN/DBW86T")
    print("  Option 2: Kaggle (requires account)")
    print("    https://www.kaggle.com/datasets/kmader/skin-cancer-mnist-ham10000")
    print(f"\nPlace files in {data_dir}/:")
    print(f"  {data_dir}/HAM10000_metadata.csv")
    print(f"  {data_dir}/images/ISIC_*.jpg  (all images in one dir)")
    print(f"  — OR unzip directly into {data_dir}/ "
          f"(HAM10000_images_part_1/, part_2/ also work)")


def _count_images(root):
    """Count image files recursively under root."""
    count = 0
    for dirpath, _, filenames in os.walk(root):
        count += sum(1 for f in filenames if _is_image(f))
    return count


def _is_image(filename):
    """Check if filename has a recognized image extension."""
    return os.path.splitext(filename.lower())[1] in IMAGE_EXTENSIONS


def _find_image_dirs(data_dir):
    """Find directories containing HAM10000 images.

    Checks common locations: images/, HAM10000_images_part_1/,
    HAM10000_images_part_2/, and data_dir itself.
    """
    candidates = [
        os.path.join(data_dir, 'images'),
        os.path.join(data_dir, 'HAM10000_images_part_1'),
        os.path.join(data_dir, 'HAM10000_images_part_2'),
        data_dir,
    ]
    return [d for d in candidates if os.path.isdir(d) and _count_images(d) > 0]


def _find_image(image_id, image_dirs):
    """Locate an image file across multiple directories."""
    for d in image_dirs:
        path = os.path.join(d, f'{image_id}.jpg')
        if os.path.isfile(path):
            return path
    return None


# ============================================================
# Data Verification & Loading
# ============================================================

def verify_skin_data(data_dir=SKIN_DIR):
    """Check that HAM10000 dataset exists locally and print a summary.

    Returns True if metadata and images are present.
    """
    metadata_path = os.path.join(data_dir, 'HAM10000_metadata.csv')

    if not os.path.isfile(metadata_path):
        print(f"HAM10000: metadata NOT FOUND at {metadata_path}")
        return False

    image_dirs = _find_image_dirs(data_dir)
    if not image_dirs:
        print(f"HAM10000: no image directories found in {data_dir}")
        return False

    # Count images per class from metadata
    class_counts = {c: 0 for c in SKIN_CLASSES}
    total = 0
    with open(metadata_path, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            dx = row['dx'].upper()
            if dx in class_counts:
                class_counts[dx] += 1
                total += 1

    n_images = sum(_count_images(d) for d in image_dirs)
    print(f"HAM10000: {total} entries in metadata, {n_images} images on disk")
    print(f"  Image dirs: {', '.join(os.path.basename(d) for d in image_dirs)}")
    for cls in SKIN_CLASSES:
        name = SKIN_CLASS_NAMES[cls]
        print(f"  {cls:<8} ({name}): {class_counts[cls]}")

    return n_images > 0


def load_skin_data(data_dir=SKIN_DIR):
    """Load HAM10000 dataset from metadata CSV and image directory.

    Parses the metadata CSV to get image_id -> (diagnosis, lesion_id),
    then locates the corresponding image files on disk.

    Returns: (image_paths, labels, lesion_ids)
        image_paths: list of str (absolute paths)
        labels: np.ndarray of int64 (0-6, index into SKIN_CLASSES)
        lesion_ids: list of str (for lesion-level splitting)
    """
    metadata_path = os.path.join(data_dir, 'HAM10000_metadata.csv')

    if not os.path.isfile(metadata_path):
        raise FileNotFoundError(
            f"Metadata not found at {metadata_path}. "
            f"Run download_skin_data() first.")

    image_dirs = _find_image_dirs(data_dir)
    if not image_dirs:
        raise FileNotFoundError(
            f"No image directories found in {data_dir}. "
            f"Run download_skin_data() first.")

    class_to_idx = {c: i for i, c in enumerate(SKIN_CLASSES)}

    image_paths = []
    labels = []
    lesion_ids = []
    missing = 0

    with open(metadata_path, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            image_id = row['image_id']
            dx = row['dx'].upper()
            lesion_id = row['lesion_id']

            if dx not in class_to_idx:
                continue

            # Find image file across all known directories
            img_path = _find_image(image_id, image_dirs)
            if img_path is None:
                missing += 1
                continue

            image_paths.append(img_path)
            labels.append(class_to_idx[dx])
            lesion_ids.append(lesion_id)

    if not image_paths:
        raise FileNotFoundError(
            f"No images found in {data_dir}. "
            f"Run download_skin_data() first.")

    labels = np.array(labels, dtype=np.int64)

    if missing > 0:
        print(f"  Warning: {missing} images in metadata not found on disk")

    # Print summary
    print(f"Loaded {len(labels)} skin images across "
          f"{SKIN_NUM_CLASSES} classes:")
    for i, cls in enumerate(SKIN_CLASSES):
        n = (labels == i).sum()
        pct = n / len(labels) * 100
        print(f"  {cls:<8} ({SKIN_CLASS_NAMES[cls]}): {n} ({pct:.1f}%)")

    n_lesions = len(set(lesion_ids))
    print(f"Unique lesions: {n_lesions} "
          f"({len(labels) / n_lesions:.1f} images/lesion avg)")

    return image_paths, labels, lesion_ids


# ============================================================
# Lesion-Level Stratified Split
# ============================================================

def skin_lesion_split(labels, lesion_ids, train_ratio=0.70, val_ratio=0.15,
                      seed=42):
    """Stratified split by class, grouped by lesion_id to prevent leakage.

    All images from the same lesion stay in the same split. Lesions are
    stratified by class to maintain class balance across splits.

    Returns: (train_idx, val_idx, test_idx) as np.ndarrays
    """
    rng = np.random.RandomState(seed)

    # Group image indices by lesion_id
    lesion_to_indices = {}
    for i, lid in enumerate(lesion_ids):
        lesion_to_indices.setdefault(lid, []).append(i)

    # Group lesions by class (use the label of the first image)
    class_lesions = {}
    for lid, indices in lesion_to_indices.items():
        cls = int(labels[indices[0]])
        class_lesions.setdefault(cls, []).append(lid)

    train_idx, val_idx, test_idx = [], [], []

    for cls in sorted(class_lesions.keys()):
        lesions = class_lesions[cls]
        rng.shuffle(lesions)
        n = len(lesions)
        n_train = max(1, int(n * train_ratio))
        n_val = max(1, int(n * val_ratio))

        for lid in lesions[:n_train]:
            train_idx.extend(lesion_to_indices[lid])
        for lid in lesions[n_train:n_train + n_val]:
            val_idx.extend(lesion_to_indices[lid])
        for lid in lesions[n_train + n_val:]:
            test_idx.extend(lesion_to_indices[lid])

    return (np.array(train_idx, dtype=np.int64),
            np.array(val_idx, dtype=np.int64),
            np.array(test_idx, dtype=np.int64))


# ============================================================
# Wrappers — delegate to image_base with skin-specific defaults
# ============================================================

def build_skin_transforms(image_size=224, augment=False):
    """Build skin image transforms. Rotation=90 for dermoscopy variation."""
    return build_image_transforms(image_size=image_size, augment=augment,
                                  rotation=90)


def build_skin_loaders(image_paths, labels, lesion_ids, train_idx, val_idx,
                       batch_size=32, num_workers=2):
    """Build DataLoaders with WeightedRandomSampler for skin training."""
    return build_image_loaders(
        image_paths, labels, train_idx, val_idx,
        num_classes=SKIN_NUM_CLASSES, rotation=90,
        batch_size=batch_size, num_workers=num_workers,
        class_names=SKIN_CLASSES)


def skin_val_report(model, val_loader, device):
    """Per-class accuracy report for epoch logging."""
    fn = make_val_report_fn(SKIN_CLASSES, SKIN_NUM_CLASSES)
    return fn(model, val_loader, device)


def train_skin_model(train_loader, val_loader, device,
                     max_epochs=60, lr_head=1e-3, lr_finetune=1e-4,
                     freeze_epochs=5, patience=15, min_epochs=10,
                     num_classes=SKIN_NUM_CLASSES, quick=False):
    """Two-phase transfer learning for skin classification.

    See image_base.train_image_model() for full documentation.
    """
    return train_image_model(
        train_loader, val_loader, device,
        classes=SKIN_CLASSES, num_classes=num_classes,
        max_epochs=max_epochs, lr_head=lr_head, lr_finetune=lr_finetune,
        freeze_epochs=freeze_epochs, patience=patience, min_epochs=min_epochs,
        quick=quick, title_prefix='Skin CNN')


def evaluate_skin_cnn(model, device, image_paths, labels, test_idx):
    """Evaluate skin CNN on the test set."""
    return evaluate_image_cnn(
        model, device, image_paths, labels, test_idx,
        classes=SKIN_CLASSES, num_classes=SKIN_NUM_CLASSES,
        title_prefix='Skin CNN')


def plot_skin_confusion_matrix(cm, accuracy):
    """Plot skin classification confusion matrix."""
    plot_image_confusion_matrix(
        cm, accuracy, SKIN_CLASSES, SKIN_NUM_CLASSES,
        title_prefix='Skin CNN')


def plot_skin_roc_curves(all_probs, true_classes):
    """Plot skin classification ROC curves."""
    plot_image_roc_curves(
        all_probs, true_classes, SKIN_CLASSES, SKIN_NUM_CLASSES,
        title_prefix='Skin CNN')


def build_skin_model_spec(model):
    """Build model spec for skin CNN export."""
    return build_image_model_spec(
        model, 'SkinCNN', SKIN_CLASSES, SKIN_NUM_CLASSES,
        class_names=SKIN_CLASS_NAMES)


def export_skin_model(model, export_dir='exported_skin_model',
                       model_name='skin_cnn'):
    """Export trained skin model for mobile deployment."""
    return export_image_model(
        model, export_dir, model_name, SKIN_CLASSES, SKIN_NUM_CLASSES,
        class_names=SKIN_CLASS_NAMES)


def classify_skin_image(image_path, model, device):
    """Classify a single dermoscopy image.

    Returns: (predicted_class_name, class_probabilities_dict)
    """
    return classify_image(
        image_path, model, device, SKIN_CLASSES, SKIN_NUM_CLASSES)
