"""Lung sound classification — ICBHI 2017 Dataset.

Multi-label CNN for respiratory sound classification (crackle/wheeze).
Part of the DxAI diagnostic toolkit.

Dataset: ICBHI 2017 Respiratory Sound Database
  - 920 recordings from 126 patients
  - 6,898 annotated respiratory cycles
"""

import os

import numpy as np
from .core import DATA_ROOT, MODEL_ROOT
from .core import (
    normalize_signal,
    butter_bandpass_filter,
    resample_signal,
    read_wav_raw,
    compute_mel_spectrogram,
    SoundDataset,
)

import torch
from torch.utils.data import DataLoader, WeightedRandomSampler


# ============================================================
# Constants
# ============================================================

from .core import DATA_ROOT

ICBHI_DIR = os.path.join(DATA_ROOT, 'icbhi_2017')
ICBHI_AUDIO_DIR = os.path.join(ICBHI_DIR, 'audio_and_txt_files')
ICBHI_DIAGNOSIS = os.path.join(ICBHI_DIR, 'patient_diagnosis.csv')
LUNG_CACHE_PATH = os.path.join(DATA_ROOT, 'lung_sound_cache.npz')

# Audio parameters — lung sounds need wider bandwidth than heart sounds
LUNG_TARGET_SR = 16000         # Hz — captures wheezes up to ~2000 Hz
LUNG_CYCLE_LEN = 5.0           # seconds — pad/truncate each cycle
LUNG_TARGET_SAMPLES = int(LUNG_TARGET_SR * LUNG_CYCLE_LEN)  # 80,000

# Spectrogram parameters — larger FFT window for finer frequency resolution
LUNG_N_FFT = 1024              # ~64 ms window at 16 kHz
LUNG_HOP_LENGTH = 256          # ~16 ms hop -> 309 time frames
LUNG_N_MELS = 64               # mel frequency bins
LUNG_FMIN = 100                # Hz — below crackle range
LUNG_FMAX = 2000               # Hz — above wheeze range

# Class names and indices (for display and confusion matrix)
LUNG_CLASSES = ['Normal', 'Crackle', 'Wheeze', 'Both']
LUNG_NUM_CLASSES = len(LUNG_CLASSES)


# ============================================================
# Data Verification
# ============================================================

def verify_icbhi_data():
    """Check that the ICBHI dataset exists locally and print a summary.

    Returns True if data is present, False otherwise.
    """
    if not os.path.isdir(ICBHI_AUDIO_DIR):
        print(f"ERROR: ICBHI data not found at {ICBHI_AUDIO_DIR}")
        print("Please download from: https://www.kaggle.com/datasets/"
              "vbookshelf/respiratory-sound-database")
        print("Unzip so that audio_and_txt_files/ is inside icbhi_2017/")
        return False

    wav_files = [f for f in os.listdir(ICBHI_AUDIO_DIR) if f.endswith('.wav')]
    txt_files = [f for f in os.listdir(ICBHI_AUDIO_DIR) if f.endswith('.txt')]
    print(f"ICBHI 2017 dataset: {len(wav_files)} audio files, "
          f"{len(txt_files)} annotation files")
    print(f"Location: {ICBHI_AUDIO_DIR}")
    return True


# ============================================================
# Annotation Parsing
# ============================================================

def parse_icbhi_annotations(audio_dir=ICBHI_AUDIO_DIR):
    """Parse all ICBHI annotation files and extract cycle metadata.

    Each .txt annotation file has lines: start_time end_time crackle wheeze
    Filename format: PatientID_RecordingIndex_ChestLocation_AcqMode_Equipment.wav

    Returns list of dicts with keys: file, patient_id, start, end, label.
    Labels: 0=Normal, 1=Crackle, 2=Wheeze, 3=Both.
    """
    cycles = []
    wav_files = sorted(f for f in os.listdir(audio_dir) if f.endswith('.wav'))

    for wav_file in wav_files:
        base = wav_file.replace('.wav', '')
        txt_path = os.path.join(audio_dir, base + '.txt')
        if not os.path.exists(txt_path):
            continue

        # Patient ID is the first token before the underscore
        patient_id = base.split('_')[0]

        with open(txt_path) as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) < 4:
                    continue
                crackle = int(parts[2])
                wheeze = int(parts[3])

                # Map to 4-class label
                if crackle and wheeze:
                    label = 3   # Both
                elif wheeze:
                    label = 2   # Wheeze only
                elif crackle:
                    label = 1   # Crackle only
                else:
                    label = 0   # Normal

                cycles.append({
                    'file': wav_file,
                    'patient_id': patient_id,
                    'start': float(parts[0]),
                    'end': float(parts[1]),
                    'label': label,
                })

    return cycles


def patient_stratified_split(cycles, train_ratio=0.70, val_ratio=0.15,
                              seed=42):
    """Split cycles by patient ID to prevent data leakage.

    All cycles from the same patient go into the same split. This is
    critical because the same patient's recordings share acoustic
    characteristics that would inflate validation metrics if leaked.
    """
    rng = np.random.RandomState(seed)

    # Group cycle indices by patient
    patient_cycles = {}
    for c in cycles:
        patient_cycles.setdefault(c['patient_id'], []).append(c)

    patients = list(patient_cycles.keys())
    rng.shuffle(patients)

    n = len(patients)
    n_train = int(n * train_ratio)
    n_val = int(n * val_ratio)

    train_patients = set(patients[:n_train])
    val_patients = set(patients[n_train:n_train + n_val])

    train_cycles = [c for c in cycles if c['patient_id'] in train_patients]
    val_cycles = [c for c in cycles if c['patient_id'] in val_patients]
    test_cycles = [c for c in cycles
                   if c['patient_id'] not in train_patients
                   and c['patient_id'] not in val_patients]

    return train_cycles, val_cycles, test_cycles


# ============================================================
# Multi-Label Helpers
# ============================================================

def labels_to_multilabel(labels):
    """Convert 4-class integer labels to multi-label [has_crackle, has_wheeze].

    Mapping: Normal=[0,0], Crackle=[1,0], Wheeze=[0,1], Both=[1,1].
    This representation lets each detector learn independently.
    """
    ml = np.zeros((len(labels), 2), dtype=np.float32)
    ml[labels == 1, 0] = 1.0   # Crackle -> has_crackle
    ml[labels == 2, 1] = 1.0   # Wheeze  -> has_wheeze
    ml[labels == 3, :] = 1.0   # Both    -> has_crackle + has_wheeze
    return ml


def multilabel_to_class(ml_preds):
    """Convert multi-label predictions back to 4-class integer labels.

    Vectorized — no Python loops.
    """
    ml_preds = np.asarray(ml_preds)
    has_crackle = ml_preds[:, 0].astype(bool)
    has_wheeze = ml_preds[:, 1].astype(bool)
    classes = np.zeros(len(ml_preds), dtype=np.int64)
    classes[has_crackle & ~has_wheeze] = 1   # Crackle only
    classes[~has_crackle & has_wheeze] = 2   # Wheeze only
    classes[has_crackle & has_wheeze] = 3    # Both
    return classes


# ============================================================
# Data Loading
# ============================================================

def extract_lung_cycle(wav_path, start_time, end_time,
                        target_sr=LUNG_TARGET_SR):
    """Extract a single respiratory cycle from a WAV file.

    Reads the full file, slices the cycle by time, resamples to target_sr,
    normalizes, and applies bandpass filtering.

    Returns the processed cycle signal, or None if the segment is empty.
    """
    signal, orig_sr = read_wav_raw(wav_path)

    start_sample = int(start_time * orig_sr)
    end_sample = int(end_time * orig_sr)
    cycle = signal[start_sample:end_sample]

    if len(cycle) == 0:
        return None

    cycle = resample_signal(cycle, orig_sr, target_sr)
    cycle = normalize_signal(cycle)
    # order=4 (not 5) for lung — gentler rolloff preserves crackle transients
    cycle = butter_bandpass_filter(cycle, LUNG_FMIN, LUNG_FMAX, target_sr,
                                   order=4)
    return cycle


def load_lung_spectrograms(cycles, use_cache=True, audio_dir=None,
                           cache_path=LUNG_CACHE_PATH, kept_out=None):
    """Load all lung cycles, compute mel spectrograms, and cache to .npz.

    Caches loaded WAV files in memory so multiple cycles from the same
    recording don't trigger redundant disk reads (920 files, 6,898 cycles).

    audio_dir defaults to ICBHI_AUDIO_DIR. cache_path=None neither reads nor
    writes a cache (pipeline jobs: the Prepare step's output is the cache).

    kept_out: an optional list; the index in `cycles` of every returned
    spectrogram is appended to it (some cycles are skipped as too short).

    Returns: (specs, labels, patient_ids, files)
    """
    audio_dir = audio_dir or ICBHI_AUDIO_DIR
    if use_cache and cache_path and os.path.exists(cache_path):
        print(f"Loading cached lung spectrograms from {cache_path}...")
        data = np.load(cache_path, allow_pickle=True)
        return (data['specs'], data['labels'],
                data['patient_ids'].tolist(), data['files'].tolist())

    all_specs, all_labels, all_pids, all_files = [], [], [], []
    errors = []

    # Cache loaded audio to avoid re-reading the same WAV for multiple cycles
    audio_cache = {}

    for i, c in enumerate(cycles):
        try:
            wav_path = os.path.join(audio_dir, c['file'])

            # Load audio (cached per file)
            if c['file'] not in audio_cache:
                audio_cache[c['file']] = read_wav_raw(wav_path)
            signal, orig_sr = audio_cache[c['file']]

            # Extract and preprocess cycle
            start_sample = int(c['start'] * orig_sr)
            end_sample = int(c['end'] * orig_sr)
            cycle = signal[start_sample:end_sample]

            if len(cycle) < 100:
                errors.append(
                    (c['file'], f"cycle too short: {c['start']}-{c['end']}"))
                continue

            cycle = resample_signal(cycle, orig_sr, LUNG_TARGET_SR)
            cycle = normalize_signal(cycle)
            cycle = butter_bandpass_filter(
                cycle, LUNG_FMIN, LUNG_FMAX, LUNG_TARGET_SR, order=4)

            mel = compute_mel_spectrogram(
                cycle, LUNG_TARGET_SR,
                n_fft=LUNG_N_FFT, hop_length=LUNG_HOP_LENGTH,
                n_mels=LUNG_N_MELS, fmin=LUNG_FMIN,
                fmax=LUNG_FMAX, target_len=LUNG_TARGET_SAMPLES)
            all_specs.append(mel)
            all_labels.append(c['label'])
            all_pids.append(c['patient_id'])
            all_files.append(c['file'])
            if kept_out is not None:
                kept_out.append(i)

        except Exception as e:
            errors.append((c['file'], str(e)))

        if (i + 1) % 1000 == 0:
            print(f"  Processed {i + 1}/{len(cycles)} cycles...")

    specs = np.array(all_specs)
    labels = np.array(all_labels, dtype=np.int64)

    if cache_path:
        np.savez_compressed(cache_path, specs=specs, labels=labels,
                            patient_ids=np.array(all_pids),
                            files=np.array(all_files))
        print(f"Cached {len(labels)} lung spectrograms to {cache_path}")
    if errors:
        print(f"Errors: {len(errors)}")
        for f, err in errors[:5]:
            print(f"  {f}: {err}")

    return specs, labels, all_pids, all_files


# ============================================================
# Training Helpers
# ============================================================

def build_lung_split_indices(all_pids, split_cycles_train, split_cycles_val,
                              split_cycles_test):
    """Map patient-level split back to spectrogram array indices.

    The spectrogram array may have fewer entries than the original cycles
    list (due to loading errors), so we match by patient ID sets.
    """
    train_pids = {c['patient_id'] for c in split_cycles_train}
    val_pids = {c['patient_id'] for c in split_cycles_val}
    test_pids = {c['patient_id'] for c in split_cycles_test}

    train_idx, val_idx, test_idx = [], [], []
    for i, pid in enumerate(all_pids):
        if pid in train_pids:
            train_idx.append(i)
        elif pid in val_pids:
            val_idx.append(i)
        elif pid in test_pids:
            test_idx.append(i)

    return np.array(train_idx), np.array(val_idx), np.array(test_idx)


def build_lung_loaders(specs, labels, pids, train_cycles, val_cycles,
                        test_cycles, batch_size=32):
    """Build DataLoaders with WeightedRandomSampler for lung training.

    The sampler balances normal vs abnormal (any adventitious sound).
    We do NOT use pos_weight in the loss — combining both caused false
    positive explosion in early experiments.

    Returns: (train_loader, val_loader, train_idx, val_idx, test_idx,
              ml_labels)
    """
    train_idx, val_idx, test_idx = build_lung_split_indices(
        pids, train_cycles, val_cycles, test_cycles)
    print(f"Train: {len(train_idx)}, Val: {len(val_idx)}, "
          f"Test: {len(test_idx)}")

    ml_labels = labels_to_multilabel(labels)
    train_ml = ml_labels[train_idx]

    train_ds = SoundDataset(specs[train_idx], train_ml, augment=True)
    val_ds = SoundDataset(specs[val_idx], ml_labels[val_idx], augment=False)

    # Binary balance: any adventitious sound vs normal
    is_abnormal = (train_ml.sum(axis=1) > 0).astype(float)
    n_pos = is_abnormal.sum()
    n_neg = len(is_abnormal) - n_pos
    sample_weights = np.where(
        is_abnormal == 1, 1.0 / max(n_pos, 1), 1.0 / max(n_neg, 1))
    sampler = WeightedRandomSampler(
        sample_weights, num_samples=len(train_ds), replacement=True)

    train_loader = DataLoader(train_ds, batch_size=batch_size, sampler=sampler)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False)

    print(f"Train abnormal: {int(n_pos)}, normal: {int(n_neg)}, "
          f"balanced via WeightedRandomSampler")
    print(f"  has_crackle: {int(train_ml[:, 0].sum())}, "
          f"has_wheeze: {int(train_ml[:, 1].sum())}")

    return train_loader, val_loader, train_idx, val_idx, test_idx, ml_labels


def lung_val_report(model, val_loader, device):
    """Compute multi-label validation metrics for epoch logging.

    Returns: "Crk sens=X% spec=Y%  Whz sens=X% spec=Y%"
    """
    model.eval()
    tp = np.zeros(2)
    fp = np.zeros(2)
    fn = np.zeros(2)
    tn = np.zeros(2)
    with torch.no_grad():
        for X_batch, y_batch in val_loader:
            X_batch, y_batch = X_batch.to(device), y_batch.to(device)
            preds = (torch.sigmoid(model(X_batch)) >= 0.5).float()
            preds_np = preds.cpu().numpy()
            true_np = y_batch.cpu().numpy()
            for t in range(2):
                tp[t] += ((preds_np[:, t] == 1) & (true_np[:, t] == 1)).sum()
                fp[t] += ((preds_np[:, t] == 1) & (true_np[:, t] == 0)).sum()
                fn[t] += ((preds_np[:, t] == 0) & (true_np[:, t] == 1)).sum()
                tn[t] += ((preds_np[:, t] == 0) & (true_np[:, t] == 0)).sum()

    sens_c = tp[0] / max(tp[0] + fn[0], 1) * 100
    spec_c = tn[0] / max(tn[0] + fp[0], 1) * 100
    sens_w = tp[1] / max(tp[1] + fn[1], 1) * 100
    spec_w = tn[1] / max(tn[1] + fp[1], 1) * 100
    return (f"Crk sens={sens_c:.0f}% spec={spec_c:.0f}%  "
            f"Whz sens={sens_w:.0f}% spec={spec_w:.0f}%")


# ============================================================
# Evaluation
# ============================================================

def evaluate_lung_cnn(model, device, specs, labels, test_idx):
    """Evaluate multi-label lung CNN on the test set.

    Prints per-task binary metrics (crackle, wheeze) and a 4-class
    confusion matrix derived from the multi-label predictions.

    Returns: (all_probs, all_preds_ml, true_classes, pred_classes, cm)
    """
    ml_labels = labels_to_multilabel(labels)
    test_ds = SoundDataset(specs[test_idx], ml_labels[test_idx], augment=False)
    test_loader = DataLoader(test_ds, batch_size=64, shuffle=False)

    model.eval()
    all_probs = []
    all_true_ml = []

    with torch.no_grad():
        for X_batch, y_batch in test_loader:
            probs = torch.sigmoid(model(X_batch.to(device))).cpu().numpy()
            all_probs.extend(probs)
            all_true_ml.extend(y_batch.numpy())

    all_probs = np.array(all_probs)
    all_true_ml = np.array(all_true_ml)
    all_preds_ml = (all_probs >= 0.5).astype(int)

    # --- Per-task binary metrics ---
    print(f"{'=' * 60}")
    print(f"Lung Sound CNN — Test Set Results (Multi-Label)")
    print(f"{'=' * 60}")

    for t, name in enumerate(['Crackle', 'Wheeze']):
        tp = ((all_preds_ml[:, t] == 1) & (all_true_ml[:, t] == 1)).sum()
        fp = ((all_preds_ml[:, t] == 1) & (all_true_ml[:, t] == 0)).sum()
        fn = ((all_preds_ml[:, t] == 0) & (all_true_ml[:, t] == 1)).sum()
        tn = ((all_preds_ml[:, t] == 0) & (all_true_ml[:, t] == 0)).sum()
        prec = tp / max(tp + fp, 1)
        recall = tp / max(tp + fn, 1)
        spec = tn / max(tn + fp, 1)
        f1 = 2 * prec * recall / max(prec + recall, 1e-9)
        acc = (tp + tn) / len(all_true_ml) * 100
        print(f"\n  {name} Detection:")
        print(f"    Accuracy:    {acc:.1f}%")
        print(f"    Sensitivity: {recall * 100:.1f}%  "
              f"(detect {name.lower()} when present)")
        print(f"    Specificity: {spec * 100:.1f}%  "
              f"(correct when no {name.lower()})")
        print(f"    Precision:   {prec * 100:.1f}%   F1: {f1:.3f}")
        print(f"    TP={tp}  FP={fp}  FN={fn}  TN={tn}")

    # --- 4-class confusion matrix (derived from multi-label) ---
    true_classes = labels[test_idx]
    pred_classes = multilabel_to_class(all_preds_ml)

    cm = np.zeros((LUNG_NUM_CLASSES, LUNG_NUM_CLASSES), dtype=int)
    for t, p in zip(true_classes, pred_classes):
        cm[t, p] += 1

    accuracy_4class = (pred_classes == true_classes).mean() * 100

    print(f"\n{'=' * 60}")
    print(f"4-Class Breakdown (derived from multi-label predictions)")
    print(f"{'=' * 60}")
    print(f"Overall 4-class Accuracy: {accuracy_4class:.1f}%")
    print(f"\n{'Class':<10} {'Precision':>10} {'Recall':>10} "
          f"{'F1':>10} {'Support':>10}")
    print(f"{'-' * 50}")
    for c in range(LUNG_NUM_CLASSES):
        tp_c = cm[c, c]
        fp_c = cm[:, c].sum() - tp_c
        fn_c = cm[c, :].sum() - tp_c
        precision = tp_c / max(tp_c + fp_c, 1)
        recall = tp_c / max(tp_c + fn_c, 1)
        f1 = 2 * precision * recall / max(precision + recall, 1e-9)
        support = cm[c, :].sum()
        print(f"{LUNG_CLASSES[c]:<10} {precision:>10.3f} {recall:>10.3f} "
              f"{f1:>10.3f} {support:>10d}")

    return all_probs, all_preds_ml, true_classes, pred_classes, cm


def plot_lung_confusion_matrix(cm, accuracy_4class):
    """Plot a 4-class confusion matrix heatmap for lung sounds."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(7, 6))
    im = ax.imshow(cm, interpolation='nearest', cmap='Blues')
    ax.figure.colorbar(im, ax=ax)
    ax.set(xticks=range(LUNG_NUM_CLASSES),
           yticks=range(LUNG_NUM_CLASSES),
           xticklabels=LUNG_CLASSES,
           yticklabels=LUNG_CLASSES,
           ylabel='True label',
           xlabel='Predicted label',
           title=(f'Lung Sound CNN — Confusion Matrix '
                  f'(4-class Acc: {accuracy_4class:.1f}%)'))

    thresh = cm.max() / 2
    for i in range(LUNG_NUM_CLASSES):
        for j in range(LUNG_NUM_CLASSES):
            ax.text(j, i, f"{cm[i, j]}", ha='center', va='center',
                    color='white' if cm[i, j] > thresh else 'black',
                    fontsize=14)

    plt.tight_layout()
    plt.show()


# ============================================================
# Model Export Spec Builder
# ============================================================

def build_lung_model_spec(model):
    """Build a model_spec dict for lung CNN export.

    Same format as the heart spec — fully describes architecture,
    preprocessing, and inference for mobile app reconstruction.
    """
    total_params = sum(p.numel() for p in model.parameters())
    return {
        "model_name": "LungSoundCNN",
        "version": "1.0",
        "task": "multi_label_classification",
        "classes": LUNG_CLASSES,
        "outputs": ["has_crackle", "has_wheeze"],
        "class_encoding": {
            "Normal": [0, 0], "Crackle": [1, 0],
            "Wheeze": [0, 1], "Both": [1, 1],
        },
        "audio_preprocessing": {
            "expected_sample_rate_hz": LUNG_TARGET_SR,
            "target_samples": LUNG_TARGET_SAMPLES,
            "cycle_length_seconds": LUNG_CYCLE_LEN,
            "note": ("If input sample rate differs, resample to "
                     "16000 Hz first."),
            "steps": [
                {"step": 1, "name": "nan_removal",
                 "description": "Replace NaN values with 0.0"},
                {"step": 2, "name": "normalize",
                 "description": "Remove DC offset, scale to [-1, 1]"},
                {"step": 3, "name": "bandpass_filter",
                 "description": "Butterworth bandpass filter",
                 "params": {"lowcut_hz": LUNG_FMIN,
                            "highcut_hz": LUNG_FMAX,
                            "order": 4, "type": "butterworth_iir"}},
            ]
        },
        "spectrogram": {
            "type": "log_mel_with_delta", "channels": 2,
            "channel_description": [
                "Channel 0: log-mel spectrogram (static)",
                "Channel 1: delta (first-order temporal derivative)"
            ],
            "params": {
                "n_fft": LUNG_N_FFT, "hop_length": LUNG_HOP_LENGTH,
                "n_mels": LUNG_N_MELS, "fmin_hz": LUNG_FMIN,
                "fmax_hz": LUNG_FMAX, "log_floor": 1e-9,
                "normalization": "per_spectrogram_zero_mean_unit_variance"
            },
            "output_shape": [2, LUNG_N_MELS, 309],
            "shape_description": "[channels, mel_bands, time_frames]",
            "delta_computation": {
                "method": "central_difference",
                "formula": "delta[:, t] = (mel[:, t+1] - mel[:, t-1]) / 2.0",
                "boundary": "forward/backward difference at edges"
            },
            "mel_filterbank": {
                "formula": "mel = 2595 * log10(1 + hz / 700)",
                "spacing": "linear_in_mel_space",
                "triangular_filters": True
            }
        },
        "architecture": {
            "type": "CNN", "framework": "PyTorch",
            "total_params": total_params,
            "input_shape": [1, 2, LUNG_N_MELS, 309],
            "input_description": "[batch, channels, mel_bands, time_frames]",
            "blocks": [
                {"block": 1,
                 "layers": "Conv2d(2,16,3,pad=1) -> BatchNorm2d(16) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,16,32,154]"},
                {"block": 2,
                 "layers": "Conv2d(16,32,3,pad=1) -> BatchNorm2d(32) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,32,16,77]"},
                {"block": 3,
                 "layers": "Conv2d(32,64,3,pad=1) -> BatchNorm2d(64) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,64,8,38]"},
                {"block": 4,
                 "layers": "Conv2d(64,128,3,pad=1) -> BatchNorm2d(128) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,128,4,19]"},
            ],
            "classifier": ("AdaptiveAvgPool2d(1) -> Flatten -> "
                           "Dropout(0.5) -> Linear(128, 2)"),
            "output": ("2 logits (not sigmoid-activated) — "
                      "[crackle_logit, wheeze_logit]")
        },
        "inference": {
            "output_type": "logits",
            "activation": "sigmoid(logits) -> [prob_crackle, prob_wheeze]",
            "threshold": 0.5,
            "decision_rule": ("prob >= 0.5 -> present, "
                            "for each output independently"),
        },
        "training_details": {
            "dataset": ("ICBHI 2017 (920 recordings, "
                       "6,898 respiratory cycles)"),
            "split": "70/15/15 patient-stratified train/val/test",
            "optimizer": "AdamW(lr=5e-4, weight_decay=1e-4)",
            "scheduler": "ReduceLROnPlateau(patience=8, factor=0.5)",
            "loss": "BCEWithLogitsLoss (no pos_weight)",
            "class_balancing": ("WeightedRandomSampler "
                              "(balance normal vs abnormal)"),
            "augmentation": ("SpecAugment (time masking, frequency masking, "
                           "Gaussian noise, time shift) plus hardware-EQ "
                           "augmentation (random spectral tilt + 0-2 "
                           "resonances on the static log-mel channel) "
                           "for robustness to microphone / chest-piece "
                           "transfer-function variability.")
        },
    }
