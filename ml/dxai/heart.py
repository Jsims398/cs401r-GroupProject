"""Heart sound classification — PhysioNet Challenge 2016.

Data loading, hand-tuned signal analysis pipeline, CNN training helpers,
and evaluation utilities for binary heart sound classification
(normal vs abnormal).

Part of the DxAI diagnostic toolkit.
"""

import csv
import os
import urllib.request

import numpy as np
import wfdb
from scipy.signal import find_peaks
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
import torch.nn as nn
from torch.utils.data import DataLoader, WeightedRandomSampler


# ============================================================
# Constants
# ============================================================

from .core import DATA_ROOT

DATA_DIR = os.path.join(DATA_ROOT, 'challenge-2016')
TRAINING_SUBFOLDERS = ['training-a', 'training-b', 'training-c',
                       'training-d', 'training-e', 'training-f']
CACHE_PATH = os.path.join(DATA_ROOT, 'heart_sound_cache_v2.npz')

# CirCor 2022 — PhysioNet Challenge 2022 pediatric phonocardiograms.
# Native sample rate is 4 kHz; we keep CirCor at native rate (target HEART_FS
# is now 4 kHz). PhysioNet 2016 (2 kHz native) is upsampled to match.
CIRCOR_DATA_DIR = os.path.join(DATA_ROOT, 'circor_2022')
CIRCOR_TRAINING_DIR = os.path.join(CIRCOR_DATA_DIR, 'training_data')
CIRCOR_METADATA_CSV = os.path.join(CIRCOR_DATA_DIR, 'training_data.csv')
CIRCOR_CACHE_PATH = os.path.join(DATA_ROOT, 'circor_sound_cache_v2.npz')
CIRCOR_FS_NATIVE = 4000
CIRCOR_PHYSIONET_BASE = 'https://physionet.org/files/circor-heart-sound/1.0.3'

# Audio parameters — target 4 kHz. PhysioNet 2016 (2 kHz native) is upsampled;
# CirCor (4 kHz native) is unchanged; Yaseen (8 kHz native) is downsampled.
# The wider band needs the higher Nyquist for RHD murmur harmonics.
HEART_FS = 4000
HEART_TARGET_SAMPLES = 40000   # 10 seconds at 4 kHz

# Spectrogram parameters — widened for RHD-suspicious blowing murmurs.
# 50 Hz lowcut keeps MS rumble (centered 50-100 Hz); 800 Hz highcut captures
# the high-pitched MR/AR regurgitation harmonics that the prior 400 Hz cutoff
# was discarding. n_fft / hop scaled by 2x with HEART_FS so the cached
# spectrogram keeps shape [2, 64, 157] — same SoundCNN input dims as before.
HEART_LOWCUT = 50              # Hz — below MS rumble fundamental
HEART_HIGHCUT = 800            # Hz — above MR/AR blowing harmonics
HEART_N_FFT = 1024             # ~256 ms window at 4 kHz
HEART_HOP_LENGTH = 256         # ~64 ms hop -> 157 time frames
HEART_N_MELS = 64              # mel frequency bins

# Output heads on the multi-label heart classifier.
HEART_HEAD_NAMES = ['audible_abnormal',
                    'has_systolic_murmur',
                    'has_diastolic_murmur']
HEART_NUM_OUTPUTS = len(HEART_HEAD_NAMES)


def local_dir(subfolder):
    """Return the local filesystem path for a training subfolder."""
    return os.path.join(DATA_DIR, subfolder)


# ============================================================
# Data Download
# ============================================================

def download_physionet_data():
    """Download PhysioNet Challenge 2016 dataset locally (idempotent).

    Uses wfdb.dl_database for the recordings and urllib for REFERENCE.csv.
    Skips subfolders that already have REFERENCE.csv present.
    """
    missing = [sf for sf in TRAINING_SUBFOLDERS
               if not os.path.isfile(os.path.join(DATA_DIR, sf, 'REFERENCE.csv'))]

    if missing:
        print(f"Downloading {len(missing)} subfolder(s): {missing}")
        for sf in missing:
            print(f"  Downloading {sf}...")
            wfdb.dl_database(f'challenge-2016/{sf}', os.path.join(DATA_DIR, sf))
            ref_path = os.path.join(DATA_DIR, sf, 'REFERENCE.csv')
            if not os.path.exists(ref_path):
                url = (f'https://physionet.org/files/challenge-2016/'
                       f'1.0.0/{sf}/REFERENCE.csv')
                urllib.request.urlretrieve(url, ref_path)
                print(f"    + REFERENCE.csv")
        print("Download complete.")
    else:
        print(f"Dataset already cached at {DATA_DIR}")


# ============================================================
# Hand-Tuned Signal Analysis
#
# These functions extract acoustic features from the bandpass-filtered
# heart sound signal. They operate on the time-domain waveform and its
# FFT, using peak detection to identify S1/S2 heart sounds and analyzing
# the gaps between them for evidence of murmurs.
# ============================================================

def _compute_psd(filtered_sig, fs):
    """Compute one-sided PSD and frequency axis (shared by spectral features).

    Returns (freqs, psd) where psd = |FFT|^2.
    """
    freqs = np.fft.rfftfreq(len(filtered_sig), 1 / fs)
    psd = np.abs(np.fft.rfft(filtered_sig)) ** 2
    return freqs, psd


def get_hrv_and_bpm(peaks, labels, fs):
    """Calculate heart rate (BPM) and heart rate variability (SDNN in ms).

    Uses S1-to-S1 intervals as the beat-to-beat measure.
    Returns (0, 0) if fewer than 3 S1 peaks are detected.
    """
    s1_indices = [peaks[i] for i, label in enumerate(labels) if label == "S1"]
    if len(s1_indices) > 2:
        intervals_ms = np.diff(s1_indices) / fs * 1000
        bpm = 60_000.0 / np.mean(intervals_ms)
        hrv = np.std(intervals_ms)
        return bpm, hrv
    return 0, 0


def get_murmur_score(filtered_sig, peaks, labels):
    """Ratio of systolic to diastolic RMS energy.

    A healthy heart has most energy in S1/S2 themselves, so the gaps
    (systole and diastole) should be quiet. A ratio near 1.0 is normal;
    elevated ratios suggest turbulent flow (murmur) during systole.
    """
    systolic_energies = []
    diastolic_energies = []
    for i in range(len(peaks) - 1):
        rms = np.sqrt(np.mean(filtered_sig[peaks[i]:peaks[i + 1]] ** 2))
        if labels[i] == "S1":
            systolic_energies.append(rms)
        else:
            diastolic_energies.append(rms)

    if diastolic_energies and np.mean(diastolic_energies) > 0:
        return np.mean(systolic_energies) / np.mean(diastolic_energies)
    return 0


def get_pure_murmur_score(filtered_sig, peaks, labels):
    """Systole/diastole energy ratio with 20% edge trimming.

    Trimming removes the S1/S2 transients from each gap segment,
    isolating the mid-gap region where murmur turbulence is most evident.
    """
    systolic_rms = []
    diastolic_rms = []
    for i in range(len(peaks) - 1):
        start, end = peaks[i], peaks[i + 1]
        dur = end - start
        # Trim 20% from each edge to exclude S1/S2 energy
        seg = filtered_sig[start + int(dur * 0.20):start + int(dur * 0.80)]
        if len(seg) > 0:
            rms = np.sqrt(np.mean(seg ** 2))
            if labels[i] == "S1":
                systolic_rms.append(rms)
            else:
                diastolic_rms.append(rms)

    if diastolic_rms and np.mean(diastolic_rms) > 0:
        return np.mean(systolic_rms) / np.mean(diastolic_rms)
    return 0


def get_absolute_intensity(filtered_sig):
    """Overall RMS power of the acoustic signal."""
    return np.sqrt(np.mean(filtered_sig ** 2))


def get_frequency_centroid(filtered_sig, fs):
    """Spectral centroid — the "pitch" of the heart sound.

    Higher centroid suggests more high-frequency content (murmur harmonics).
    """
    freqs, psd = _compute_psd(filtered_sig, fs)
    magnitude = np.sqrt(psd)  # amplitude spectrum
    return np.sum(freqs * magnitude) / np.sum(magnitude)


def get_spectral_flatness(filtered_sig):
    """Spectral flatness (Wiener entropy): ratio of geometric to arithmetic mean.

    Values near 1.0 indicate noise-like (flat) spectrum; lower values
    indicate tonal/harmonic content. A small floor is added to avoid log(0).
    """
    freqs_unused, psd = _compute_psd(filtered_sig, 1)  # fs unused for flatness
    psd += np.max(psd) * 1e-6  # numerical floor
    log_mean = np.exp(np.mean(np.log(psd)))
    return log_mean / np.mean(psd)


def get_spectral_spread(filtered_sig, fs):
    """Spectral spread — standard deviation of the PSD around its centroid.

    Broader spread suggests more complex spectral content (murmurs, stenosis).
    """
    freqs, psd = _compute_psd(filtered_sig, fs)
    centroid = np.sum(freqs * psd) / np.sum(psd)
    variance = np.sum(((freqs - centroid) ** 2) * psd) / np.sum(psd)
    return np.sqrt(variance)


def get_high_freq_ratio(filtered_sig, fs):
    """Percentage of total PSD energy above 150 Hz.

    High-frequency blowing sounds can indicate valvular regurgitation.
    """
    freqs, psd = _compute_psd(filtered_sig, fs)
    return np.sum(psd[freqs > 150]) / np.sum(psd) * 100


def detect_arrhythmia(peaks, labels, fs):
    """Flag S1 peaks whose interval deviates >20% from the mean.

    Returns list of sample indices of irregular beats.
    """
    s1_indices = [peaks[i] for i, label in enumerate(labels) if label == "S1"]
    intervals = np.diff(s1_indices)
    if len(intervals) < 2:
        return []
    avg_int = np.mean(intervals)
    return [s1_indices[i + 1] for i, interval in enumerate(intervals)
            if abs(interval - avg_int) / avg_int > 0.20]


def get_gap_segments(filtered_sig, peaks, labels, target_label="S1", trim=0.20):
    """Concatenate trimmed mid-gap segments for a given phase.

    Used to isolate systolic or diastolic content for detailed analysis.
    """
    segments = []
    for i in range(len(peaks) - 1):
        if labels[i] == target_label:
            start, end = peaks[i], peaks[i + 1]
            dur = end - start
            seg = filtered_sig[start + int(dur * trim):start + int(dur * (1 - trim))]
            if len(seg) > 10:
                segments.append(seg)
    return np.concatenate(segments) if segments else filtered_sig


def get_beat_consistency(filtered_sig, peaks, labels, trim=0.20):
    """Coefficient of variation of per-beat systolic RMS.

    High CV indicates inconsistent beat amplitudes (possible arrhythmia
    or intermittent murmur).
    """
    rms_values = []
    for i in range(len(peaks) - 1):
        if labels[i] == "S1":
            start, end = peaks[i], peaks[i + 1]
            dur = end - start
            seg = filtered_sig[start + int(dur * trim):start + int(dur * (1 - trim))]
            if len(seg) > 0:
                rms_values.append(np.sqrt(np.mean(seg ** 2)))
    if len(rms_values) < 2:
        return 1.0
    return np.std(rms_values) / (np.mean(rms_values) + 1e-9)


def calculate_composite_murmur_score(res):
    """Combine hand-crafted features into a 0-10 composite murmur score.

    Weights and thresholds were calibrated empirically from the PhysioNet
    2016 feature distributions. This scoring only achieves ~50% accuracy.

    Components:
      - ratio_score (0-4): systole/diastole energy deviation from 1.0
      - spread_score (0-2): spectral breadth above baseline
      - whistle_score (0-3): high-frequency energy ratio
      - intensity_score (0-1): overall signal power
    """
    ratio_dev = abs(res['pure_ratio'] - 1.0)
    ratio_score = np.clip((ratio_dev - 0.05) * 5, 0, 4)
    spread_score = np.clip((res['spread'] - 24) / 8, 0, 2)
    whistle_score = np.clip((res['hf_ratio'] - 0.5) * 0.8, 0, 3)
    intensity_score = np.clip((res['intensity'] - 0.06) * 10, 0, 1)
    total = ratio_score + spread_score + whistle_score + intensity_score
    return np.round(np.clip(total, 0, 10), 2)


def stethoscope_pipeline(record_name, subfolder):
    """Full hand-tuned analysis pipeline for a single heart recording.

    Loads the record from disk, applies bandpass filtering, detects peaks,
    labels S1/S2, and computes all acoustic features + composite score.

    Returns a dict with features, waveform data, and visualization metadata.
    """
    rec_path = os.path.join(local_dir(subfolder), record_name)
    header = wfdb.rdheader(rec_path)
    sampto = min(header.sig_len, HEART_TARGET_SAMPLES)
    record = wfdb.rdrecord(rec_path, sampto=sampto)
    fs = record.fs
    raw_sig = record.p_signal[:, 0]

    standardized_sig = normalize_signal(raw_sig)
    filtered = butter_bandpass_filter(
        standardized_sig, HEART_LOWCUT, HEART_HIGHCUT, fs)

    # Peak detection on squared envelope (energy peaks = heart sounds)
    envelope = filtered ** 2
    peaks, _ = find_peaks(
        envelope, height=np.mean(envelope) * 2.5, distance=fs / 10)

    # Fallback for recordings with very few detectable peaks
    if len(peaks) < 3:
        return {
            'pure_ratio': 1.0, 'intensity': get_absolute_intensity(filtered),
            'pitch': 0, 'flatness': 0, 'spread': 0, 'hf_ratio': 0,
            'beat_consistency': 1.0, 'bpm': 0, 'hrv': 0,
            'clinical_score': 0.0,
            'filtered': filtered, 'fs': fs, 'peaks': peaks,
            'labels': ["S1"] * len(peaks),
            'irregular_peaks': [],
            'time': np.arange(len(filtered)) / fs,
        }

    # Label peaks as S1 or S2 based on inter-peak interval:
    # shorter gap = S1->S2 (systole), longer gap = S2->S1 (diastole)
    intervals = np.diff(peaks)
    thresh = np.mean(intervals)
    labels = ["S1"]
    for gap in intervals:
        labels.append("S2" if gap < thresh else "S1")

    # Extract all features
    bpm, hrv = get_hrv_and_bpm(peaks, labels, fs)
    pure_murmur_score = get_pure_murmur_score(filtered, peaks, labels)
    abs_intensity = get_absolute_intensity(filtered)
    freq_pitch = get_frequency_centroid(filtered, fs)
    beat_consistency = get_beat_consistency(filtered, peaks, labels)
    flatness = get_spectral_flatness(filtered)
    spread = get_spectral_spread(filtered, fs)
    hf_ratio = get_high_freq_ratio(filtered, fs)

    temp_res = {
        'pure_ratio': pure_murmur_score, 'intensity': abs_intensity,
        'pitch': freq_pitch, 'flatness': flatness, 'spread': spread,
        'hf_ratio': hf_ratio, 'beat_consistency': beat_consistency,
        'bpm': bpm, 'hrv': hrv,
    }
    clinical_score = calculate_composite_murmur_score(temp_res)

    results = temp_res.copy()
    results.update({
        'filtered': filtered, 'fs': fs, 'peaks': peaks, 'labels': labels,
        'clinical_score': clinical_score,
        'irregular_peaks': detect_arrhythmia(peaks, labels, fs),
        'time': np.arange(len(filtered)) / fs,
    })
    return results


# ============================================================
# Diagnostic Report & Visualization
# ============================================================

def generate_diagnostic_report(physionet_resource, record_id):
    """Print a text diagnostic report for a heart recording.

    Args:
        physionet_resource: (record_name, subfolder) tuple.
        record_id: display label for the report header.
    """
    res = stethoscope_pipeline(physionet_resource[0], physionet_resource[1])
    score = res['clinical_score']

    if score < 2.0:
        status = "NORMAL / LOW RISK"
        note = ("Heart sounds are clean and rhythmic with minimal "
                "high-frequency turbulence.")
    elif score < 6.0:
        status = "MODERATE RISK / OBSERVATION"
        note = ("Mild turbulence or timing irregularities detected. "
                "Monitor for changes.")
    else:
        status = "HIGH RISK / PATHOLOGY DETECTED"
        note = "Significant acoustic markers of valvular disease identified."

    pathology_clues = []
    if res['pure_ratio'] > 1.5:
        pathology_clues.append("Significant Systolic Murmur (Gap Turbulence)")
    if res['hf_ratio'] > 1.0:
        pathology_clues.append(
            "High-Frequency Blowing (Possible Regurgitation)")
    if res['spread'] > 35 and res['intensity'] > 0.12:
        pathology_clues.append(
            "Broad-spectrum Harshness (Possible Stenosis)")

    print(f"{'=' * 45}")
    print(f"DIAGNOSTIC SUMMARY: {record_id}")
    print(f"Status: {status}")
    print(f"Clinical Score: {score}/10.0")
    print(f"{'-' * 45}")
    print(f"Primary Markers:")
    print(f" - Intensity: {res['intensity']:.4f} (Ref: ~0.08)")
    print(f" - HF Ratio:  {res['hf_ratio']:.2f}% (Ref: <0.5%)")
    print(f" - Timing:    {res['pure_ratio']:.2f} (Ref: 1.0)")
    print(f"Assessment: {note}")
    if pathology_clues:
        print(f"Findings: {', '.join(pathology_clues)}")
    print(f"{'=' * 45}\n")


def plot_stethoscope_report(res, title, cnn_prob=None):
    """Plot waveform + spectrogram for a heart recording.

    Top panel: filtered signal with irregular beat markers.
    Bottom panel: time-frequency spectrogram (0-500 Hz).
    """
    import matplotlib.pyplot as plt

    plt.figure(figsize=(15, 10))

    # --- Waveform ---
    plt.subplot(2, 1, 1)
    plt.plot(res['time'], res['filtered'], color='#2c3e50', alpha=0.7)

    # Mark irregular beats
    arrhythmia_labeled = False
    for p in res['irregular_peaks']:
        lbl = ("Irregular Beat (>20% off avg rhythm)"
               if not arrhythmia_labeled else None)
        plt.axvline(res['time'][p], color='yellow', alpha=0.3, lw=10,
                    label=lbl)
        arrhythmia_labeled = True
    if arrhythmia_labeled:
        plt.legend(loc='upper right', fontsize=9)

    subtitle = f"Pulse: {res['bpm']:.1f} BPM | HRV: {res['hrv']:.1f}ms"
    if cnn_prob is not None:
        cnn_label = "ABNORMAL" if cnn_prob >= 0.35 else "NORMAL"
        subtitle += f" | CNN: {cnn_prob:.1%} -> {cnn_label}"
    subtitle += f" | Hand-tuned score: {res['clinical_score']:.2f}/10"
    plt.title(f"{title}\n{subtitle}")
    plt.ylabel("Amplitude")

    # --- Spectrogram ---
    plt.subplot(2, 1, 2)
    plt.specgram(res['filtered'], Fs=res['fs'], NFFT=256, noverlap=128,
                 cmap='magma')
    plt.ylim(0, 500)
    plt.ylabel("Frequency (Hz)")
    plt.xlabel("Time (s)")
    plt.show()


# ============================================================
# Data Loading
# ============================================================

def load_reference_local(subfolder):
    """Read ground-truth labels from REFERENCE.csv.

    Returns dict mapping record_name -> label (0=normal, 1=abnormal).
    """
    ref_path = os.path.join(local_dir(subfolder), 'REFERENCE.csv')
    refs = {}
    with open(ref_path) as f:
        for line in f:
            parts = line.strip().split(',')
            if len(parts) == 2:
                refs[parts[0]] = int(parts[1])
    return refs


def load_all_spectrograms(subfolders=TRAINING_SUBFOLDERS, use_cache=True):
    """Load all PhysioNet 2016 records, compute mel spectrograms, cache to .npz.

    Each record's audio is upsampled from its native 2 kHz to ``HEART_FS``
    (4 kHz) so that the spectrogram band can extend to 800 Hz with margin.
    Returned labels are shaped (N, 3) for the multi-head heart classifier
    [audible_abnormal, has_systolic, has_diastolic]; PhysioNet only supplies
    the audible_abnormal label, so the other two columns are masked out
    via a parallel (N, 3) mask array.

    Returns: (specs, labels, masks, record_ids, subfolder_ids)
    """
    if use_cache and os.path.exists(CACHE_PATH):
        print(f"Loading cached spectrograms from {CACHE_PATH}...")
        data = np.load(CACHE_PATH, allow_pickle=True)
        return (data['specs'], data['labels'], data['masks'],
                data['record_ids'].tolist(), data['subfolder_ids'].tolist())

    all_specs, all_labels, all_masks, all_recs, all_sfs = [], [], [], [], []
    errors = []

    for sf in subfolders:
        refs = load_reference_local(sf)
        print(f"{sf}: {len(refs)} records...", end=" ")
        count = 0
        for rec, label in refs.items():
            try:
                rec_path = os.path.join(local_dir(sf), rec)
                header = wfdb.rdheader(rec_path)
                # Read up to (native_fs / HEART_FS) * target seconds of audio,
                # then upsample so the post-resample buffer is HEART_TARGET_SAMPLES.
                native_target = int(HEART_TARGET_SAMPLES * header.fs / HEART_FS)
                record = wfdb.rdrecord(
                    rec_path, sampto=min(header.sig_len, native_target))
                sig = np.nan_to_num(record.p_signal[:, 0], nan=0.0)
                if record.fs != HEART_FS:
                    sig = resample_signal(sig, record.fs, HEART_FS)
                if len(sig) > HEART_TARGET_SAMPLES:
                    sig = sig[:HEART_TARGET_SAMPLES]
                sig = normalize_signal(sig)
                filtered = butter_bandpass_filter(
                    sig, HEART_LOWCUT, HEART_HIGHCUT, HEART_FS)
                mel = compute_mel_spectrogram(
                    filtered, HEART_FS,
                    n_fft=HEART_N_FFT, hop_length=HEART_HOP_LENGTH,
                    n_mels=HEART_N_MELS, fmin=HEART_LOWCUT,
                    fmax=HEART_HIGHCUT, target_len=HEART_TARGET_SAMPLES)
                all_specs.append(mel)
                all_labels.append([1.0 if label == 1 else 0.0, 0.0, 0.0])
                # Mask: only the audible_abnormal head has a real label here.
                all_masks.append([1.0, 0.0, 0.0])
                all_recs.append(rec)
                all_sfs.append(sf)
                count += 1
            except Exception as e:
                errors.append((rec, sf, str(e)))
        print(f"{count} loaded")

    specs = np.array(all_specs)
    labels = np.array(all_labels, dtype=np.float32)
    masks = np.array(all_masks, dtype=np.float32)

    np.savez_compressed(CACHE_PATH, specs=specs, labels=labels, masks=masks,
                        record_ids=np.array(all_recs),
                        subfolder_ids=np.array(all_sfs))
    print(f"\nCached {len(labels)} spectrograms to {CACHE_PATH}")
    if errors:
        print(f"Errors: {len(errors)}")
        for rec, sf, err in errors[:5]:
            print(f"  {sf}/{rec}: {err}")

    return specs, labels, masks, all_recs, all_sfs


# ============================================================
# CirCor 2022 Dataset (PhysioNet Challenge 2022)
#
# Pediatric phonocardiogram dataset with patient-level murmur
# annotations (Present / Absent / Unknown) recorded at 4 kHz from
# multiple auscultation sites. Each patient contributes several
# recordings; we treat each recording as a training example but track
# patient IDs so train/val/test splits stay patient-disjoint.
# ============================================================

def download_circor_data():
    """Download CirCor 2022 dataset locally (idempotent).

    Uses direct PhysioNet HTTPS URLs rather than wfdb.dl_database because
    wfdb's version-resolution path breaks on this dataset (double-appends
    "1.0.3"). We fetch RECORDS to enumerate the recordings and pull the
    .wav and .hea files for each; .tsv (segmentation) and .txt
    (per-patient clinical notes) are skipped — the loader doesn't need
    them. The patient-level metadata CSV is fetched separately.
    """
    have_csv = os.path.isfile(CIRCOR_METADATA_CSV)
    have_wavs = (os.path.isdir(CIRCOR_TRAINING_DIR) and
                 any(f.endswith('.wav') for f in os.listdir(CIRCOR_TRAINING_DIR)))
    if have_csv and have_wavs:
        n = len([f for f in os.listdir(CIRCOR_TRAINING_DIR) if f.endswith('.wav')])
        print(f"CirCor 2022 already cached at {CIRCOR_DATA_DIR} ({n} recordings)")
        return

    os.makedirs(CIRCOR_TRAINING_DIR, exist_ok=True)
    print(f"Downloading CirCor 2022 dataset to {CIRCOR_DATA_DIR}...")
    print("  (This is ~3-5 GB and may take several minutes.)")

    # 1. Metadata CSV (small, fetch first so we can fail fast on auth issues).
    if not have_csv:
        urllib.request.urlretrieve(
            f'{CIRCOR_PHYSIONET_BASE}/training_data.csv', CIRCOR_METADATA_CSV)

    # 2. Enumerate recordings from RECORDS (lines like "training_data/2530_AV").
    records_url = f'{CIRCOR_PHYSIONET_BASE}/RECORDS'
    with urllib.request.urlopen(records_url) as resp:
        record_lines = resp.read().decode('utf-8').splitlines()
    records = [line.strip() for line in record_lines if line.strip()]
    print(f"  RECORDS lists {len(records)} recordings; downloading...")

    n_downloaded = 0
    for i, rec_path in enumerate(records):
        # rec_path looks like "training_data/2530_AV"
        rel_dir, basename = os.path.split(rec_path)
        local_dir_path = os.path.join(CIRCOR_DATA_DIR, rel_dir)
        os.makedirs(local_dir_path, exist_ok=True)
        for ext in ('.wav', '.hea'):
            local_path = os.path.join(local_dir_path, basename + ext)
            if os.path.isfile(local_path):
                continue
            url = f'{CIRCOR_PHYSIONET_BASE}/{rec_path}{ext}'
            try:
                urllib.request.urlretrieve(url, local_path)
                n_downloaded += 1
            except Exception as e:
                print(f"    skip {rec_path}{ext}: {e}")
        if (i + 1) % 200 == 0:
            print(f"  {i + 1}/{len(records)} recordings processed "
                  f"({n_downloaded} files fetched this run)")

    print(f"CirCor download complete ({n_downloaded} files fetched).")


def parse_circor_metadata(csv_path=CIRCOR_METADATA_CSV, include_unknown=False):
    """Read CirCor's patient-level metadata CSV and yield label rows.

    Returns a list of ``(patient_id, label_triple)`` tuples where
    ``label_triple = (audible_abnormal, has_systolic, has_diastolic)``
    each in {0, 1}. The triple is derived as follows:

    - ``audible_abnormal`` = 1 iff Murmur=Present (audible). Murmur=Absent
      yields 0; Murmur=Unknown is skipped unless ``include_unknown=True``
      (in which case it is treated as positive on the abnormal head,
      mask-only on the two murmur-type heads).
    - ``has_systolic`` = 1 iff Murmur=Present AND ``Systolic murmur timing``
      column is non-empty (the patient has a documented systolic murmur).
    - ``has_diastolic`` = 1 iff Murmur=Present AND ``Diastolic murmur
      timing`` column is non-empty.

    Returns a third element ``mask_triple`` indicating which heads have
    real supervision for this patient (1 = supervised, 0 = mask).
    Specifically: Murmur=Absent rows have full mask (we know there is no
    murmur of either type → all three heads supervised at 0). Murmur=Unknown
    rows, if included, have only the abnormal head supervised.

    Each tuple is ``(patient_id, label_triple, mask_triple)``.
    """
    rows = []
    with open(csv_path, newline='') as f:
        reader = csv.DictReader(f)
        for r in reader:
            pid = r.get('Patient ID') or r.get('patient_id')
            murmur = (r.get('Murmur') or '').strip().lower()
            if not pid:
                continue

            sys_timing = (r.get('Systolic murmur timing') or '').strip().lower()
            dia_timing = (r.get('Diastolic murmur timing') or '').strip().lower()
            has_sys = 1 if sys_timing not in ('', 'nan') else 0
            has_dia = 1 if dia_timing not in ('', 'nan') else 0

            if murmur == 'present':
                rows.append((pid, (1, has_sys, has_dia), (1, 1, 1)))
            elif murmur == 'absent':
                rows.append((pid, (0, 0, 0), (1, 1, 1)))
            elif include_unknown and murmur == 'unknown':
                # Unknown: precautionary positive on abnormal head only.
                rows.append((pid, (1, 0, 0), (1, 0, 0)))
            # else: skip Unknown
    return rows


def load_circor_spectrograms(use_cache=True, include_unknown=False):
    """Load all CirCor recordings, compute mel spectrograms, cache to .npz.

    CirCor is natively 4 kHz which matches the new HEART_FS — no
    resampling. Each WAV produces a per-recording row whose labels and
    mask come from the patient-level metadata via parse_circor_metadata
    (multi-label triple). All three heads are supervised for Present and
    Absent rows; Unknown rows (if included) supervise only the abnormal
    head.

    Returns: (specs, labels, masks, record_ids, patient_ids)
    """
    if use_cache and os.path.exists(CIRCOR_CACHE_PATH):
        print(f"Loading cached CirCor spectrograms from {CIRCOR_CACHE_PATH}...")
        data = np.load(CIRCOR_CACHE_PATH, allow_pickle=True)
        return (data['specs'], data['labels'], data['masks'],
                data['record_ids'].tolist(), data['patient_ids'].tolist())

    patient_rows = parse_circor_metadata(include_unknown=include_unknown)
    print(f"CirCor: {len(patient_rows)} patients after label filtering "
          f"({'incl. Unknown→[1,_,_]' if include_unknown else 'Unknowns skipped'})")

    all_specs, all_labels, all_masks, all_recs, all_pids = [], [], [], [], []
    errors = []

    for pid, label_triple, mask_triple in patient_rows:
        # Each patient has several recordings — one per auscultation site.
        prefix = f"{pid}_"
        try:
            wav_files = sorted(f for f in os.listdir(CIRCOR_TRAINING_DIR)
                               if f.startswith(prefix) and f.endswith('.wav'))
        except FileNotFoundError:
            errors.append((pid, 'training_data dir missing'))
            break

        for wav_name in wav_files:
            wav_path = os.path.join(CIRCOR_TRAINING_DIR, wav_name)
            try:
                sig, sr = read_wav_raw(wav_path)
                sig = np.nan_to_num(sig, nan=0.0)
                if sr != HEART_FS:
                    sig = resample_signal(sig, sr, HEART_FS)
                if len(sig) > HEART_TARGET_SAMPLES:
                    sig = sig[:HEART_TARGET_SAMPLES]
                sig = normalize_signal(sig)
                filtered = butter_bandpass_filter(
                    sig, HEART_LOWCUT, HEART_HIGHCUT, HEART_FS)
                mel = compute_mel_spectrogram(
                    filtered, HEART_FS,
                    n_fft=HEART_N_FFT, hop_length=HEART_HOP_LENGTH,
                    n_mels=HEART_N_MELS, fmin=HEART_LOWCUT,
                    fmax=HEART_HIGHCUT, target_len=HEART_TARGET_SAMPLES)
                all_specs.append(mel)
                all_labels.append(list(label_triple))
                all_masks.append(list(mask_triple))
                all_recs.append(os.path.splitext(wav_name)[0])
                all_pids.append(pid)
            except Exception as e:
                errors.append((wav_name, str(e)))

    specs = np.array(all_specs)
    labels = np.array(all_labels, dtype=np.float32)
    masks = np.array(all_masks, dtype=np.float32)

    np.savez_compressed(CIRCOR_CACHE_PATH, specs=specs, labels=labels,
                        masks=masks,
                        record_ids=np.array(all_recs),
                        patient_ids=np.array(all_pids))
    print(f"Cached {len(labels)} CirCor spectrograms to {CIRCOR_CACHE_PATH}")
    if errors:
        print(f"  Errors: {len(errors)}")
        for name, err in errors[:5]:
            print(f"    {name}: {err}")

    return specs, labels, masks, all_recs, all_pids


def load_combined_heart_data(use_cache=True, include_circor=True,
                             include_yaseen=True,
                             include_circor_unknown=False):
    """Load PhysioNet 2016 + CirCor 2022 + Yaseen 2018 and concatenate.

    All three sources contribute to a multi-head heart classifier with
    outputs [audible_abnormal, has_systolic_murmur, has_diastolic_murmur].
    Each sample carries a (3,) mask so individual heads can be muted when
    their label is unknown (PhysioNet supervises only the abnormal head).

    Returns: (specs, labels, masks, record_ids, subfolder_ids, group_ids)

    ``subfolder_ids`` is kept for compatibility with the existing
    PhysioNet-facing helpers — CirCor rows get ``'circor_2022'`` and
    Yaseen rows get ``'yaseen_<class>'``. ``group_ids`` is a per-row
    group key suitable for ``stratified_split(..., group_ids=...)``:
    PhysioNet and Yaseen rows get unique singleton-group keys, CirCor
    rows share a key per patient.
    """
    specs_a, labels_a, masks_a, recs_a, sfs_a = load_all_spectrograms(
        use_cache=use_cache)
    groups_a = [f"physio_{sf}_{r}" for sf, r in zip(sfs_a, recs_a)]
    parts_specs = [specs_a]
    parts_labels = [labels_a]
    parts_masks = [masks_a]
    parts_recs = list(recs_a)
    parts_sfs = list(sfs_a)
    parts_groups = list(groups_a)
    n_physio = len(labels_a)
    n_circor = 0
    n_yaseen = 0

    if include_circor:
        specs_b, labels_b, masks_b, recs_b, pids_b = load_circor_spectrograms(
            use_cache=use_cache, include_unknown=include_circor_unknown)
        if len(specs_b) > 0:
            parts_specs.append(specs_b)
            parts_labels.append(labels_b)
            parts_masks.append(masks_b)
            parts_recs += list(recs_b)
            parts_sfs += ['circor_2022'] * len(recs_b)
            parts_groups += [f"circor_{p}" for p in pids_b]
            n_circor = len(labels_b)

    if include_yaseen:
        # Imported here to avoid a hard dependency for callers that don't
        # need Yaseen (e.g., earlier notebook cells).
        from .yaseen import load_yaseen_spectrograms
        specs_c, labels_c, masks_c, recs_c, classes_c = load_yaseen_spectrograms(
            use_cache=use_cache)
        if len(specs_c) > 0:
            parts_specs.append(specs_c)
            parts_labels.append(labels_c)
            parts_masks.append(masks_c)
            parts_recs += list(recs_c)
            parts_sfs += [f"yaseen_{c}" for c in classes_c]
            parts_groups += [f"yaseen_{r}" for r in recs_c]
            n_yaseen = len(labels_c)

    specs = np.concatenate(parts_specs, axis=0)
    labels = np.concatenate(parts_labels, axis=0)
    masks = np.concatenate(parts_masks, axis=0)

    # Summary by head — only count supervised rows.
    head_summary = []
    for h, name in enumerate(HEART_HEAD_NAMES):
        sup = masks[:, h] > 0
        n_pos = int(((labels[:, h] > 0.5) & sup).sum())
        n_sup = int(sup.sum())
        head_summary.append(f"{name}={n_pos}/{n_sup}")
    print(f"Combined heart dataset: {len(labels)} recordings "
          f"(PhysioNet 2016: {n_physio} | CirCor 2022: {n_circor} | "
          f"Yaseen 2018: {n_yaseen})")
    print(f"  Per-head positives/supervised: {', '.join(head_summary)}")
    return specs, labels, masks, parts_recs, parts_sfs, parts_groups


def stratified_split(labels, train_ratio=0.70, val_ratio=0.15, seed=42,
                     group_ids=None):
    """Split indices into train/val/test with stratified class balance.

    Both the positive and negative classes are split independently,
    then combined and shuffled so each split has the same class ratio.

    If ``group_ids`` is provided, all indices sharing a group id are
    forced into the same split (group-aware stratification). Used to
    prevent patient-level leakage when CirCor recordings — which have
    multiple per-patient — are mixed with PhysioNet 2016 records.
    Within each class, groups (not records) are split by ratio.

    If ``labels`` is 2-D (the multi-head case) we stratify on the first
    column — the ``audible_abnormal`` head — since it has supervision
    across every dataset. The other heads ride along.
    """
    rng = np.random.RandomState(seed)

    labels = np.asarray(labels)
    strat_labels = labels[:, 0] if labels.ndim > 1 else labels

    if group_ids is None:
        idx_pos = np.where(strat_labels == 1)[0]
        idx_neg = np.where(strat_labels == 0)[0]
        rng.shuffle(idx_pos)
        rng.shuffle(idx_neg)

        def split_arr(arr):
            n = len(arr)
            n_train = int(n * train_ratio)
            n_val = int(n * val_ratio)
            return (arr[:n_train], arr[n_train:n_train + n_val],
                    arr[n_train + n_val:])

        tr_p, va_p, te_p = split_arr(idx_pos)
        tr_n, va_n, te_n = split_arr(idx_neg)
    else:
        # Build a {group_id: (label, [indices])} map. Each group is
        # expected to have a single label; if labels disagree we use
        # the majority and warn.
        group_ids = np.asarray(group_ids)
        groups = {}
        for i, gid in enumerate(group_ids):
            groups.setdefault(gid, []).append(i)

        pos_groups, neg_groups = [], []
        for gid, idxs in groups.items():
            grp_labels = strat_labels[idxs]
            grp_label = 1 if grp_labels.mean() >= 0.5 else 0
            (pos_groups if grp_label == 1 else neg_groups).append(idxs)

        rng.shuffle(pos_groups)
        rng.shuffle(neg_groups)

        def split_groups(group_list):
            n = len(group_list)
            n_train = int(n * train_ratio)
            n_val = int(n * val_ratio)
            train = np.concatenate(group_list[:n_train]) if n_train else np.array([], dtype=int)
            val = np.concatenate(group_list[n_train:n_train + n_val]) if n_val else np.array([], dtype=int)
            test_groups = group_list[n_train + n_val:]
            test = np.concatenate(test_groups) if test_groups else np.array([], dtype=int)
            return train, val, test

        tr_p, va_p, te_p = split_groups(pos_groups)
        tr_n, va_n, te_n = split_groups(neg_groups)

    train_idx = np.concatenate([tr_p, tr_n])
    val_idx = np.concatenate([va_p, va_n])
    test_idx = np.concatenate([te_p, te_n])
    rng.shuffle(train_idx)
    rng.shuffle(val_idx)
    rng.shuffle(test_idx)

    return train_idx, val_idx, test_idx


# ============================================================
# Training Helpers
# ============================================================

class MaskedSoundDataset(SoundDataset):
    """SoundDataset variant that also yields a per-element label mask.

    The mask is a (num_outputs,) float tensor with 1.0 on heads that have
    supervision for this sample and 0.0 on heads whose label should be
    ignored. Used to mix datasets that don't all label the same heads
    (e.g., PhysioNet 2016 has only the audible_abnormal label).
    """

    def __init__(self, spectrograms, labels, masks, augment=False):
        super().__init__(spectrograms, labels, augment=augment)
        self.masks = masks

    def __getitem__(self, idx):
        x, y = super().__getitem__(idx)
        m = torch.as_tensor(self.masks[idx])
        return x, y, m


class MaskedBCEWithLogitsLoss(nn.Module):
    """BCE-with-logits that respects a per-element label mask.

    ``forward(logits, target, mask)`` computes BCE per element, multiplies
    by the mask (zeroing out the contribution of unsupervised heads), then
    averages over the number of supervised elements. ``pos_weight`` is
    applied per-output column, broadcast over the batch.
    """

    def __init__(self, pos_weight=None):
        super().__init__()
        if pos_weight is not None:
            self.register_buffer('pos_weight',
                                 torch.as_tensor(pos_weight, dtype=torch.float32))
        else:
            self.pos_weight = None

    def forward(self, logits, target, mask):
        per_elem = nn.functional.binary_cross_entropy_with_logits(
            logits, target, reduction='none',
            pos_weight=self.pos_weight)
        masked = per_elem * mask
        denom = mask.sum().clamp(min=1.0)
        return masked.sum() / denom


def build_heart_loaders(specs, labels, masks, train_idx, val_idx, batch_size=32):
    """Build DataLoaders for the multi-head heart classifier.

    Yields (spec, label_triple, mask_triple) batches. The training sampler
    rebalances the abnormal head (column 0) because it's the primary
    screen and CirCor's Murmur-Absent class outnumbers Present; the
    systolic/diastolic heads are balanced implicitly by their pos_weight
    in MaskedBCEWithLogitsLoss.
    """
    train_labels = labels[train_idx]
    train_masks = masks[train_idx]
    train_ds = MaskedSoundDataset(specs[train_idx], train_labels, train_masks,
                                  augment=True)
    val_ds = MaskedSoundDataset(specs[val_idx], labels[val_idx], masks[val_idx],
                                augment=False)

    # Sampler weights from the abnormal head (column 0), respecting its mask.
    abn_label = train_labels[:, 0]
    abn_mask = train_masks[:, 0]
    sup = abn_mask > 0
    n_pos = max(int(((abn_label == 1) & sup).sum()), 1)
    n_neg = max(int(((abn_label == 0) & sup).sum()), 1)
    sample_weights = np.where(abn_label == 1, 1.0 / n_pos, 1.0 / n_neg)
    sample_weights = np.where(sup, sample_weights, 1e-6)
    sampler = WeightedRandomSampler(
        sample_weights, num_samples=len(train_ds), replacement=True)

    train_loader = DataLoader(train_ds, batch_size=batch_size, sampler=sampler)
    val_loader = DataLoader(val_ds, batch_size=batch_size, shuffle=False)

    print(f"Training: abnormal head {n_pos} pos + {n_neg} neg (supervised), "
          f"balanced via WeightedRandomSampler")
    return train_loader, val_loader


def heart_val_report(model, val_loader, device):
    """Compute per-head validation metrics for epoch logging.

    Iterates over a MaskedSoundDataset val loader and reports sensitivity
    + specificity per head, only counting samples where the head is
    supervised (mask=1). Returns a compact string like
    "abn=87%/82% sys=72%/91% dia=45%/96%".
    """
    model.eval()
    H = HEART_NUM_OUTPUTS
    tp = torch.zeros(H); tn = torch.zeros(H)
    fp = torch.zeros(H); fn = torch.zeros(H)
    with torch.no_grad():
        for batch in val_loader:
            X_batch, y_batch, m_batch = batch
            X_batch = X_batch.to(device)
            y_batch = y_batch.to(device)
            m_batch = m_batch.to(device)
            preds = (torch.sigmoid(model(X_batch)) >= 0.5).float()
            sup = m_batch > 0
            for h in range(H):
                s = sup[:, h]
                yh = y_batch[:, h][s]
                ph = preds[:, h][s]
                tp[h] += ((ph == 1) & (yh == 1)).sum().item()
                tn[h] += ((ph == 0) & (yh == 0)).sum().item()
                fp[h] += ((ph == 1) & (yh == 0)).sum().item()
                fn[h] += ((ph == 0) & (yh == 1)).sum().item()
    short = ['abn', 'sys', 'dia']
    parts = []
    for h in range(H):
        sens = tp[h].item() / max(tp[h].item() + fn[h].item(), 1) * 100
        spec = tn[h].item() / max(tn[h].item() + fp[h].item(), 1) * 100
        parts.append(f"{short[h]}={sens:.0f}%/{spec:.0f}%")
    return '  '.join(parts) + '  (sens/spec)'


# ============================================================
# Evaluation
# ============================================================

def validate_cnn(model, device, specs, labels, masks, record_ids, subfolder_ids,
                 indices, threshold=0.35):
    """Run CNN inference on a subset and return per-record results.

    Each result dict contains:
      - record, subfolder
      - true / pred / score: abnormal-head ground truth, decision, prob
      - score_systolic, score_diastolic: probabilities from the other heads
      - mask: 3-tuple indicating which heads are supervised for this row
        (the abnormal head is supervised everywhere except masked Unknowns)
    The ``true`` / ``pred`` shortcuts continue to refer to the abnormal
    head so the existing print/plot helpers stay compatible.
    """
    masks = np.asarray(masks)
    ds = SoundDataset(specs[indices], labels[indices], augment=False)
    loader = DataLoader(ds, batch_size=64, shuffle=False)

    all_probs = []
    model.eval()
    with torch.no_grad():
        for X_batch, _ in loader:
            probs = torch.sigmoid(model(X_batch.to(device))).cpu().numpy()
            all_probs.extend(probs)

    rec_arr = np.asarray(record_ids)
    sf_arr = np.asarray(subfolder_ids)
    results = []
    for i, idx in enumerate(indices):
        prob_triple = np.asarray(all_probs[i]).reshape(-1)
        prob_abn = float(prob_triple[0])
        prob_sys = float(prob_triple[1]) if prob_triple.size > 1 else float('nan')
        prob_dia = float(prob_triple[2]) if prob_triple.size > 2 else float('nan')
        mask_triple = tuple(float(v) for v in masks[idx])
        results.append({
            'record': rec_arr[idx],
            'subfolder': sf_arr[idx],
            'true': 1 if labels[idx, 0] == 1.0 else -1,
            'pred': 1 if prob_abn >= threshold else -1,
            'score': prob_abn,
            'score_systolic': prob_sys,
            'score_diastolic': prob_dia,
            'true_systolic': int(labels[idx, 1]) if mask_triple[1] > 0 else None,
            'true_diastolic': int(labels[idx, 2]) if mask_triple[2] > 0 else None,
            'mask': mask_triple,
        })
    return results


def cnn_score_record(rec, sf, model, device):
    """Score a single PhysioNet 2016 record from disk.

    Returns a dict with all three head probabilities:
    {'abnormal', 'systolic', 'diastolic'}. The model is the multi-head
    SoundCNN (num_outputs=3).
    """
    rec_path = os.path.join(local_dir(sf), rec)
    header = wfdb.rdheader(rec_path)
    native_target = int(HEART_TARGET_SAMPLES * header.fs / HEART_FS)
    record = wfdb.rdrecord(rec_path,
                           sampto=min(header.sig_len, native_target))
    sig = np.nan_to_num(record.p_signal[:, 0], nan=0.0)
    if record.fs != HEART_FS:
        sig = resample_signal(sig, record.fs, HEART_FS)
    if len(sig) > HEART_TARGET_SAMPLES:
        sig = sig[:HEART_TARGET_SAMPLES]
    sig = normalize_signal(sig)
    filtered = butter_bandpass_filter(
        sig, HEART_LOWCUT, HEART_HIGHCUT, HEART_FS)
    mel = compute_mel_spectrogram(
        filtered, HEART_FS,
        n_fft=HEART_N_FFT, hop_length=HEART_HOP_LENGTH,
        n_mels=HEART_N_MELS, fmin=HEART_LOWCUT,
        fmax=HEART_HIGHCUT, target_len=HEART_TARGET_SAMPLES)
    x = torch.from_numpy(mel[np.newaxis]).float().to(device)
    model.eval()
    with torch.no_grad():
        probs = torch.sigmoid(model(x)).cpu().numpy().reshape(-1)
    return {'abnormal': float(probs[0]),
            'systolic': float(probs[1]) if probs.size > 1 else None,
            'diastolic': float(probs[2]) if probs.size > 2 else None}


def print_multihead_report(results):
    """Per-head sensitivity / specificity / AUC on the supervised subset.

    Skips a head's stats when no row in ``results`` has supervision for it
    (e.g., the PhysioNet-only val split would have no systolic/diastolic
    supervision). Decision threshold is fixed at 0.5 for the murmur-type
    heads to surface a simple "what would the model say today" view; tune
    via the JSON spec on deployment.
    """
    print(f"\n{'=' * 60}")
    print("MULTI-HEAD VALIDATION (per supervised row)")
    print(f"{'=' * 60}")
    head_specs = [
        ('audible_abnormal', 'score',           'true',             0.35),
        ('has_systolic_murmur',  'score_systolic',  'true_systolic',  0.5),
        ('has_diastolic_murmur', 'score_diastolic', 'true_diastolic', 0.5),
    ]
    for name, score_key, true_key, thresh in head_specs:
        sup = [r for r in results if r.get(true_key) is not None]
        if not sup:
            print(f"  {name}: no supervised rows in this split")
            continue
        scores = np.array([r[score_key] for r in sup])
        trues = np.array([1 if r[true_key] == 1 else 0 for r in sup])
        preds = (scores >= thresh).astype(int)
        tp = int(((preds == 1) & (trues == 1)).sum())
        tn = int(((preds == 0) & (trues == 0)).sum())
        fp = int(((preds == 1) & (trues == 0)).sum())
        fn = int(((preds == 0) & (trues == 1)).sum())
        sens = tp / max(tp + fn, 1) * 100
        spec = tn / max(tn + fp, 1) * 100
        # AUC via the same vectorized trick as plot_roc_curve_cnn.
        ts = np.linspace(0, 1, 200)
        p = (scores[None, :] >= ts[:, None]).astype(int)
        pos = trues == 1; neg = trues == 0
        tprs = (p & pos[None]).sum(1) / max(pos.sum(), 1)
        fprs = (p & neg[None]).sum(1) / max(neg.sum(), 1)
        order = np.argsort(fprs)
        auc = float(np.trapezoid(tprs[order], fprs[order]))
        print(f"  {name:<22}  n={len(sup):>4}  "
              f"sens={sens:>5.1f}%  spec={spec:>5.1f}%  AUC={auc:.3f}  "
              f"(thresh={thresh})")
    print(f"{'=' * 60}")


def print_validation_report(results, errors):
    """Print confusion matrix and key classification metrics."""
    tp = sum(1 for r in results if r['true'] == 1 and r['pred'] == 1)
    tn = sum(1 for r in results if r['true'] == -1 and r['pred'] == -1)
    fp = sum(1 for r in results if r['true'] == -1 and r['pred'] == 1)
    fn = sum(1 for r in results if r['true'] == 1 and r['pred'] == -1)
    total = tp + tn + fp + fn

    sensitivity = tp / (tp + fn) if (tp + fn) > 0 else 0
    specificity = tn / (tn + fp) if (tn + fp) > 0 else 0
    ppv = tp / (tp + fp) if (tp + fp) > 0 else 0
    accuracy = (tp + tn) / total if total > 0 else 0
    f1 = 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) > 0 else 0

    print(f"\n{'=' * 50}")
    print(f"VALIDATION RESULTS  ({total} records, {len(errors)} skipped)")
    print(f"{'=' * 50}")
    print(f"\nConfusion Matrix:")
    print(f"                 Predicted")
    print(f"                 Normal   Abnormal")
    print(f"  Actual Normal  {tn:>6}   {fp:>8}")
    print(f"  Actual Abnorm  {fn:>6}   {tp:>8}")
    print(f"\nMetrics:")
    print(f"  Accuracy:    {accuracy * 100:5.1f}%")
    print(f"  Sensitivity: {sensitivity * 100:5.1f}%  (abnormal correctly caught)")
    print(f"  Specificity: {specificity * 100:5.1f}%  (normal correctly cleared)")
    print(f"  Precision:   {ppv * 100:5.1f}%")
    print(f"  F1 Score:    {f1:.3f}")
    print(f"\n  PhysioNet 2016 winner benchmark: ~86% accuracy")
    if errors:
        print(f"\nSkipped records ({len(errors)}):")
        for rec, sf, err in errors[:10]:
            print(f"  {sf}/{rec}: {err}")
    print(f"{'=' * 50}")


def plot_roc_curve_cnn(results):
    """Plot ROC curve and score distribution histogram.

    Left panel: ROC with AUC, optimal threshold, and default threshold markers.
    Right panel: score histograms for normal vs abnormal records.
    All threshold computations are fully vectorized (no Python loops).
    """
    import matplotlib.pyplot as plt

    true_labels = np.array([r['true'] for r in results])
    scores = np.array([r['score'] for r in results])

    # Vectorized ROC computation across all thresholds simultaneously
    thresholds = np.linspace(0, 1, 500)
    # (n_thresholds, n_samples) broadcast comparison
    preds = (scores[np.newaxis, :] >= thresholds[:, np.newaxis]).astype(int)
    pos_mask = (true_labels == 1)
    neg_mask = (true_labels == -1)
    # Sum over samples axis for each threshold
    tp = (preds & pos_mask[np.newaxis, :]).sum(axis=1)
    fn = ((1 - preds) & pos_mask[np.newaxis, :]).sum(axis=1)
    fp = (preds & neg_mask[np.newaxis, :]).sum(axis=1)
    tn = ((1 - preds) & neg_mask[np.newaxis, :]).sum(axis=1)

    tprs = np.where(tp + fn > 0, tp / (tp + fn), 0).astype(float)
    fprs = np.where(fp + tn > 0, fp / (fp + tn), 0).astype(float)

    # AUC via trapezoidal integration (sorted by FPR)
    sort_idx = np.argsort(fprs)
    auc = np.trapezoid(tprs[sort_idx], fprs[sort_idx])

    # Optimal threshold: closest point to (0, 1) corner
    distances = np.sqrt(fprs ** 2 + (1 - tprs) ** 2)
    optimal_idx = np.argmin(distances)
    optimal_t = thresholds[optimal_idx]
    current_idx = np.argmin(np.abs(thresholds - 0.35))

    # --- Plot ---
    fig, axes = plt.subplots(1, 2, figsize=(14, 6))

    ax = axes[0]
    ax.plot(fprs, tprs, color='#2980b9', lw=2,
            label=f'CNN  (AUC = {auc:.3f})')
    ax.plot([0, 1], [0, 1], 'k--', lw=1,
            label='Random chance  (AUC = 0.500)')
    ax.scatter(fprs[optimal_idx], tprs[optimal_idx], s=120, color='#27ae60',
               zorder=5, label=(f'Optimal threshold = {optimal_t:.2f}  '
                                f'(TPR {tprs[optimal_idx]:.2f} / '
                                f'FPR {fprs[optimal_idx]:.2f})'))
    ax.scatter(fprs[current_idx], tprs[current_idx], s=120, marker='D',
               color='#e74c3c', zorder=5,
               label=(f'Default threshold = 0.35  '
                      f'(TPR {tprs[current_idx]:.2f} / '
                      f'FPR {fprs[current_idx]:.2f})'))
    ax.set_xlabel('False Positive Rate  (1 - Specificity)')
    ax.set_ylabel('True Positive Rate  (Sensitivity)')
    ax.set_title('ROC Curve — CNN Classifier')
    ax.legend(loc='lower right', fontsize=9)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.grid(alpha=0.3)

    ax2 = axes[1]
    bins = np.linspace(0, 1, 40)
    ax2.hist(scores[true_labels == -1], bins=bins, alpha=0.6, color='#27ae60',
             label='Normal (-1)')
    ax2.hist(scores[true_labels == 1], bins=bins, alpha=0.6, color='#e74c3c',
             label='Abnormal (1)')
    ax2.axvline(0.35, color='#e74c3c', ls='--', lw=1.5,
                label='Default threshold (0.35)')
    ax2.axvline(optimal_t, color='#27ae60', ls='--', lw=1.5,
                label=f'Optimal threshold ({optimal_t:.2f})')
    ax2.set_xlabel('CNN Probability (Abnormal)')
    ax2.set_ylabel('Record Count')
    ax2.set_title('Score Distribution by True Label')
    ax2.legend(fontsize=9)
    ax2.grid(alpha=0.3)

    plt.tight_layout()
    plt.show()

    print(f"\nAUC: {auc:.3f}")
    print(f"Optimal threshold: {optimal_t:.2f}  ->  "
          f"Sensitivity {tprs[optimal_idx] * 100:.1f}% / "
          f"Specificity {(1 - fprs[optimal_idx]) * 100:.1f}%")
    print(f"Default threshold: 0.35  ->  "
          f"Sensitivity {tprs[current_idx] * 100:.1f}% / "
          f"Specificity {(1 - fprs[current_idx]) * 100:.1f}%")


def threshold_tradeoff_table_cnn(results,
                                  sensitivity_targets=(0.70, 0.75, 0.80,
                                                       0.85, 0.90, 0.95)):
    """Print a table of threshold vs sensitivity/specificity tradeoffs.

    For each target sensitivity, finds the threshold that achieves it
    while maximizing specificity. Fully vectorized computation.
    """
    true_labels = np.array([r['true'] for r in results])
    scores = np.array([r['score'] for r in results])
    thresholds = np.linspace(0, 1, 1000)

    # Vectorized: (n_thresholds, n_samples)
    preds = (scores[np.newaxis, :] >= thresholds[:, np.newaxis]).astype(int)
    pos_mask = (true_labels == 1)
    neg_mask = (true_labels == -1)
    tp = (preds & pos_mask[np.newaxis, :]).sum(axis=1)
    fn = ((1 - preds) & pos_mask[np.newaxis, :]).sum(axis=1)
    fp = (preds & neg_mask[np.newaxis, :]).sum(axis=1)
    tn = ((1 - preds) & neg_mask[np.newaxis, :]).sum(axis=1)
    sens = np.where(tp + fn > 0, tp / (tp + fn), 0).astype(float)
    spec = np.where(fp + tn > 0, tn / (fp + tn), 0).astype(float)

    print(f"{'Target Sens':>12} {'Threshold':>10} {'Actual Sens':>12} "
          f"{'Specificity':>12} {'TP':>5} {'FN':>5} {'FP':>6} {'TN':>6}")
    print("-" * 75)

    for target in sensitivity_targets:
        mask = sens >= target
        if not mask.any():
            print(f"{target * 100:>11.0f}%  "
                  f"{'-- no threshold achieves this':>50}")
            continue
        # Among thresholds meeting the sensitivity target, pick highest specificity
        best_i = np.where(mask)[0][np.argmax(spec[mask])]
        print(f"{target * 100:>11.0f}%  {thresholds[best_i]:>10.3f}  "
              f"{sens[best_i] * 100:>11.1f}%  {spec[best_i] * 100:>11.1f}%  "
              f"{tp[best_i]:>5} {fn[best_i]:>5} {fp[best_i]:>6} {tn[best_i]:>6}")

    print()
    print("Interpretation: score >= threshold -> predicted Abnormal")
    print("For a screening app, 80-85% sensitivity is a reasonable minimum.")


# ============================================================
# Model Export Spec Builder
# ============================================================

def build_heart_model_spec(model):
    """Build a model_spec dict for heart CNN export.

    This JSON fully describes the model architecture, preprocessing
    pipeline, and inference parameters so a mobile app can reconstruct
    everything. The model is now multi-head (3 outputs) for RHD-aware
    screening: ``audible_abnormal`` is the general screen, while
    ``has_systolic_murmur`` and ``has_diastolic_murmur`` expose the
    murmur-type signal that distinguishes regurgitation (RHD-relevant)
    from innocent pediatric flow murmurs.
    """
    total_params = sum(p.numel() for p in model.parameters())
    return {
        "model_name": "HeartSoundCNN",
        "version": "2.0",
        "task": "multilabel_classification",
        "heads": HEART_HEAD_NAMES,
        "head_descriptions": {
            "audible_abnormal":
                "General screen — probability the recording contains "
                "any audible abnormality (murmur, arrhythmia, or other).",
            "has_systolic_murmur":
                "Probability of a systolic murmur. RHD-suspicious when "
                "combined with apical location and grade >= II/VI "
                "(mitral regurgitation pattern).",
            "has_diastolic_murmur":
                "Probability of a diastolic murmur. In a child, a "
                "diastolic murmur is highly suspicious for pathology "
                "(aortic regurgitation or mitral stenosis — both "
                "RHD-relevant).",
        },
        "rhd_screening_notes": [
            "This model screens for AUDIBLE heart-sound abnormalities. "
            "About 28% of clinically-abnormal pediatric cases in the "
            "training data have no audible murmur (echo-only findings); "
            "phono cannot detect those. The WHF 2012 RHD diagnostic "
            "criteria are echocardiography-based for this reason.",
            "Recommended decision logic: if audible_abnormal >= 0.35 "
            "OR has_diastolic_murmur >= 0.5, refer for clinician review. "
            "A 'normal' result does not rule out subclinical RHD.",
        ],
        "audio_preprocessing": {
            "expected_sample_rate_hz": HEART_FS,
            "target_samples": HEART_TARGET_SAMPLES,
            "note": (f"If input sample rate differs, resample to "
                     f"{HEART_FS} Hz first."),
            "steps": [
                {"step": 1, "name": "nan_removal",
                 "description": "Replace NaN values with 0.0"},
                {"step": 2, "name": "resample_to_target",
                 "description":
                    f"Resample to {HEART_FS} Hz (CirCor native; "
                    "upsample 2 kHz PhysioNet, downsample 8 kHz Yaseen)."},
                {"step": 3, "name": "trim_or_pad",
                 "description":
                    f"Trim or zero-pad to exactly {HEART_TARGET_SAMPLES} "
                    f"samples ({HEART_TARGET_SAMPLES // HEART_FS}s)."},
                {"step": 4, "name": "normalize",
                 "description": "Remove DC offset, scale to [-1, 1]"},
                {"step": 5, "name": "bandpass_filter",
                 "description":
                    "Butterworth bandpass filter; widened from "
                    "25-400 Hz to 50-800 Hz so high-pitched blowing "
                    "regurgitation murmurs are not clipped.",
                 "params": {"lowcut_hz": HEART_LOWCUT,
                            "highcut_hz": HEART_HIGHCUT,
                            "order": 5, "type": "butterworth_iir"}},
            ]
        },
        "spectrogram": {
            "type": "log_mel_with_delta", "channels": 2,
            "channel_description": [
                "Channel 0: log-mel spectrogram (static)",
                "Channel 1: delta (first-order temporal derivative)"
            ],
            "params": {
                "n_fft": HEART_N_FFT, "hop_length": HEART_HOP_LENGTH,
                "n_mels": HEART_N_MELS, "fmin_hz": HEART_LOWCUT,
                "fmax_hz": HEART_HIGHCUT, "log_floor": 1e-9,
                "normalization": "per_spectrogram_zero_mean_unit_variance"
            },
            "output_shape": [2, 64, 157],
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
            "input_shape": [1, 2, 64, 157],
            "input_description": "[batch, channels, mel_bands, time_frames]",
            "blocks": [
                {"block": 1,
                 "layers": "Conv2d(2,16,3,pad=1) -> BatchNorm2d(16) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,16,32,78]"},
                {"block": 2,
                 "layers": "Conv2d(16,32,3,pad=1) -> BatchNorm2d(32) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,32,16,39]"},
                {"block": 3,
                 "layers": "Conv2d(32,64,3,pad=1) -> BatchNorm2d(64) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,64,8,19]"},
                {"block": 4,
                 "layers": "Conv2d(64,128,3,pad=1) -> BatchNorm2d(128) -> ReLU -> MaxPool2d(2)",
                 "output": "[B,128,4,9]"},
            ],
            "classifier": (f"AdaptiveAvgPool2d(1) -> Flatten -> "
                           f"Dropout(0.5) -> Linear(128, {HEART_NUM_OUTPUTS})"),
            "output": f"{HEART_NUM_OUTPUTS} logits (sigmoid per element)"
        },
        "inference": {
            "output_type": "logit_vector",
            "output_shape": [1, HEART_NUM_OUTPUTS],
            "activation": "sigmoid per element -> per-head probability",
            "thresholds": {
                "audible_abnormal":     0.35,
                "has_systolic_murmur":  0.50,
                "has_diastolic_murmur": 0.50,
            },
            "decision_rule":
                "Flag for clinician review if audible_abnormal >= 0.35 "
                "OR has_diastolic_murmur >= 0.50. When flagged, surface "
                "the systolic / diastolic probabilities so the user knows "
                "which pattern was detected.",
        },
        "training_details": {
            "datasets": [
                "PhysioNet Challenge 2016 (~3,240 recordings, adult, "
                "upsampled 2->4 kHz, only audible_abnormal head supervised)",
                "CirCor DigiScope 2022 (~3,000 pediatric recordings, "
                "Murmur Present/Absent labels + Systolic/Diastolic timing "
                "fields; Unknown excluded)",
                "Yaseen 2018 (~1,000 clips with explicit MR / MS / AS / "
                "MVP / Normal classes; downsampled 8->4 kHz)",
            ],
            "split": ("70/15/15 stratified on audible_abnormal, "
                      "patient-grouped for CirCor to prevent leakage"),
            "optimizer": "AdamW(lr=1e-3, weight_decay=1e-4)",
            "scheduler": "ReduceLROnPlateau(patience=8, factor=0.5)",
            "loss": ("MaskedBCEWithLogitsLoss with pos_weight=[1, 1, 8] "
                     "(diastolic head is heavily imbalanced; mask zeroes "
                     "out unsupervised heads per-sample)"),
            "class_balancing": ("WeightedRandomSampler on audible_abnormal; "
                                "other heads balanced via pos_weight"),
            "augmentation": (
                "SpecAugment (time masking, frequency masking, "
                "Gaussian noise, time shift) plus hardware-EQ "
                "augmentation: random spectral tilt (±4 dB) and 0-2 "
                "narrow resonances (±2 dB) on the static log-mel "
                "channel, to harden the model against AudioMoth "
                "unit-to-unit variability (±4 dB measured) and the "
                "transfer function of the 3D-printed stethoscope-head "
                "coupler + diaphragm."),
        },
    }
