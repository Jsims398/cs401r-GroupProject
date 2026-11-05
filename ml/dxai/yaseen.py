"""Yaseen 2018 heart sound dataset.

Mendeley Data DOI 10.17632/jbtmkx33t8.3 — 1,000 PCG recordings across
five classes: Normal (N), Aortic Stenosis (AS), Mitral Regurgitation (MR),
Mitral Stenosis (MS), Mitral Valve Prolapse (MVP). Recordings are ~3-5 s
long, mono, typically 8 kHz.

We use Yaseen to expose the heart classifier to clean examples of the
valvular lesions associated with rheumatic heart disease — MR and MS in
particular. Labels are mapped onto the project's three-head scheme as:

    Normal -> [audible_abnormal=0, has_systolic=0, has_diastolic=0]
    AS     -> [1, 1, 0]   # systolic ejection murmur
    MR     -> [1, 1, 0]   # holosystolic
    MVP    -> [1, 1, 0]   # mid-late systolic
    MS     -> [1, 0, 1]   # mid-diastolic rumble

Part of the DxAI diagnostic toolkit.
"""

import os
import urllib.request

import numpy as np

from .core import (
    DATA_ROOT,
    normalize_signal,
    butter_bandpass_filter,
    resample_signal,
    read_wav_raw,
    compute_mel_spectrogram,
)
from .heart import (
    HEART_FS,
    HEART_TARGET_SAMPLES,
    HEART_LOWCUT,
    HEART_HIGHCUT,
    HEART_N_FFT,
    HEART_HOP_LENGTH,
    HEART_N_MELS,
)


YASEEN_DATA_DIR = os.path.join(DATA_ROOT, 'yaseen_2018')
YASEEN_CACHE_PATH = os.path.join(DATA_ROOT, 'yaseen_cache.npz')
YASEEN_DOI_URL = 'https://data.mendeley.com/datasets/jbtmkx33t8/3'

# Class folder name -> (audible_abnormal, has_systolic, has_diastolic).
# Folder name matching is case-insensitive and tolerant of common variants.
YASEEN_LABEL_MAP = {
    'n':   (0, 0, 0),
    'normal': (0, 0, 0),
    'as':  (1, 1, 0),
    'aortic_stenosis': (1, 1, 0),
    'mr':  (1, 1, 0),
    'mitral_regurgitation': (1, 1, 0),
    'mvp': (1, 1, 0),
    'mitral_valve_prolapse': (1, 1, 0),
    'ms':  (1, 0, 1),
    'mitral_stenosis': (1, 0, 1),
}


def _normalize_class_name(raw):
    return raw.strip().lower().replace(' ', '_').replace('-', '_')


def _has_audio(root):
    if not os.path.isdir(root):
        return False
    for _, _, files in os.walk(root):
        if any(f.lower().endswith('.wav') for f in files):
            return True
    return False


def download_yaseen_data():
    """Locate the Yaseen 2018 dataset locally; print manual fallback if absent.

    Mendeley's direct download URLs are signed/short-lived and unreliable
    for automated fetches, so this function does NOT attempt a programmatic
    download. It simply verifies the dataset is present under
    ``data/yaseen_2018/`` and, if not, prints the exact steps to fetch
    and extract it manually. Once extracted, the loader is layout-tolerant
    (walks the directory tree and maps any folder named N/AS/MR/MS/MVP
    or their long forms to the right class).
    """
    if _has_audio(YASEEN_DATA_DIR):
        wavs = sum(1 for _, _, fs in os.walk(YASEEN_DATA_DIR)
                   for f in fs if f.lower().endswith('.wav'))
        print(f"Yaseen 2018 already present at {YASEEN_DATA_DIR} "
              f"({wavs} WAV files found)")
        return

    os.makedirs(YASEEN_DATA_DIR, exist_ok=True)
    print(f"Yaseen 2018 dataset not found at {YASEEN_DATA_DIR}.")
    print("Manual setup (Mendeley does not allow stable programmatic downloads):")
    print(f"  1. Open {YASEEN_DOI_URL} in a browser.")
    print("  2. Click 'Download All' (a ~200 MB zip).")
    print(f"  3. Extract the zip into: {YASEEN_DATA_DIR}")
    print("     The loader walks the tree, so any layout works as long")
    print("     as the leaf folders are named N / AS / MR / MS / MVP")
    print("     (or their long-form equivalents).")
    print("  4. Re-run this cell — load_yaseen_spectrograms() will pick it up.")


def _label_for_path(wav_path):
    """Walk up from a WAV path to find a recognized class folder name."""
    parts = wav_path.replace(YASEEN_DATA_DIR, '', 1).split(os.sep)
    for part in reversed(parts):
        key = _normalize_class_name(part)
        if key in YASEEN_LABEL_MAP:
            return key, YASEEN_LABEL_MAP[key]
    return None, None


def load_yaseen_spectrograms(use_cache=True):
    """Load Yaseen recordings, compute mel spectrograms, cache to .npz.

    Walks ``YASEEN_DATA_DIR`` looking for WAV files inside class-named
    folders (N, AS, MR, MS, MVP — case-insensitive, accepts long forms).
    Each WAV is resampled to HEART_FS (4 kHz), preprocessed with the
    same bandpass + log-mel pipeline as the heart classifier, and
    labelled per ``YASEEN_LABEL_MAP``. All three heads are fully
    supervised on this data (mask = [1, 1, 1]).

    Returns: (specs, labels, masks, record_ids, class_keys)
    """
    if use_cache and os.path.exists(YASEEN_CACHE_PATH):
        print(f"Loading cached Yaseen spectrograms from {YASEEN_CACHE_PATH}...")
        data = np.load(YASEEN_CACHE_PATH, allow_pickle=True)
        return (data['specs'], data['labels'], data['masks'],
                data['record_ids'].tolist(), data['class_keys'].tolist())

    if not _has_audio(YASEEN_DATA_DIR):
        print(f"Yaseen 2018: no audio found under {YASEEN_DATA_DIR} — "
              "call download_yaseen_data() for setup instructions.")
        empty_specs = np.zeros((0, 2, HEART_N_MELS, 1), dtype=np.float32)
        empty_labels = np.zeros((0, 3), dtype=np.float32)
        empty_masks = np.zeros((0, 3), dtype=np.float32)
        return empty_specs, empty_labels, empty_masks, [], []

    all_specs, all_labels, all_masks, all_recs, all_classes = [], [], [], [], []
    errors = []
    n_skipped_uncategorized = 0

    for root, _, files in os.walk(YASEEN_DATA_DIR):
        for fname in files:
            if not fname.lower().endswith('.wav'):
                continue
            wav_path = os.path.join(root, fname)
            class_key, triple = _label_for_path(wav_path)
            if triple is None:
                n_skipped_uncategorized += 1
                continue
            try:
                sig, sr = read_wav_raw(wav_path)
                sig = np.nan_to_num(sig, nan=0.0)
                if sr != HEART_FS:
                    sig = resample_signal(sig, sr, HEART_FS)
                # Yaseen clips are short (~3-5 s). Center-pad with zeros so
                # every example reaches HEART_TARGET_SAMPLES; longer clips
                # are truncated.
                if len(sig) > HEART_TARGET_SAMPLES:
                    sig = sig[:HEART_TARGET_SAMPLES]
                elif len(sig) < HEART_TARGET_SAMPLES:
                    sig = np.pad(sig, (0, HEART_TARGET_SAMPLES - len(sig)))
                sig = normalize_signal(sig)
                filtered = butter_bandpass_filter(
                    sig, HEART_LOWCUT, HEART_HIGHCUT, HEART_FS)
                mel = compute_mel_spectrogram(
                    filtered, HEART_FS,
                    n_fft=HEART_N_FFT, hop_length=HEART_HOP_LENGTH,
                    n_mels=HEART_N_MELS, fmin=HEART_LOWCUT,
                    fmax=HEART_HIGHCUT, target_len=HEART_TARGET_SAMPLES)
                all_specs.append(mel)
                all_labels.append(list(triple))
                all_masks.append([1.0, 1.0, 1.0])
                all_recs.append(os.path.splitext(fname)[0])
                all_classes.append(class_key)
            except Exception as e:
                errors.append((wav_path, str(e)))

    specs = np.array(all_specs)
    labels = np.array(all_labels, dtype=np.float32)
    masks = np.array(all_masks, dtype=np.float32)

    np.savez_compressed(YASEEN_CACHE_PATH, specs=specs, labels=labels,
                        masks=masks,
                        record_ids=np.array(all_recs),
                        class_keys=np.array(all_classes))
    by_class = {c: all_classes.count(c) for c in set(all_classes)}
    print(f"Cached {len(labels)} Yaseen spectrograms to {YASEEN_CACHE_PATH}")
    print(f"  By class: {by_class}")
    if n_skipped_uncategorized:
        print(f"  Skipped {n_skipped_uncategorized} WAVs (no recognized "
              "class folder in their path)")
    if errors:
        print(f"  Errors: {len(errors)}")
        for path, err in errors[:5]:
            print(f"    {path}: {err}")

    return specs, labels, masks, all_recs, all_classes
