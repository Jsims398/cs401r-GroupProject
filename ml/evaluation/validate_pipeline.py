"""
Validate that the Kotlin preprocessing pipeline matches Python.

Run from the DxAI/ directory:
    python validate_pipeline.py

Requires: exported heart model at ../DxAI_models/exported_heart_model/heart_sound_cnn.pt
and test WAVs at ../DxAI_App/android/app/src/main/assets/test/a0001.wav etc.

What this checks
----------------
Pipeline A — Python reference (exact match to heart.py::cnn_score_record):
  resample → trim(40000) → normalize → bandpass@4kHz → mel(target_len=40000)

Pipeline B — Kotlin-equivalent (matches MelSpectrogram.fromPcm after order fix):
  resample → trim(40960) → normalize → bandpass@4kHz → mel(target_len=40960)

If both pipelines give the same decision (refer/normal), Kotlin is correct.
The probability delta printed for each head tells you how much the 40960 vs
40000 padding difference matters in practice.
"""

import os, sys, wave
import numpy as np
import torch
from scipy.signal import butter, lfilter, stft as scipy_stft

# ── Paths ─────────────────────────────────────────────────────────────────────

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PT   = os.path.join(SCRIPT_DIR, "..", "DxAI_models",
                          "exported_heart_model", "heart_sound_cnn.pt")

# Same files bundled in Android assets/test/
TEST_WAVS = {
    "a0001": os.path.join(SCRIPT_DIR, "..", "DxAI_App", "android",
                          "app", "src", "main", "assets", "test", "a0001.wav"),
    "a0007": os.path.join(SCRIPT_DIR, "..", "DxAI_App", "android",
                          "app", "src", "main", "assets", "test", "a0007.wav"),
}

# ── Model constants (from heart_sound_cnn_spec.json v2.0) ────────────────────

HEART_FS      = 4000
TARGET_40000  = 40000                           # Python reference target_len
TARGET_40960  = (157 - 1) * 256 + 1024         # = 40960; Kotlin targetLen for 157 frames
FMIN, FMAX    = 50, 800
N_FFT, HOP    = 1024, 256
N_MELS        = 64
FILTER_ORDER  = 5

THR_ABNORMAL  = 0.35
THR_DIASTOLIC = 0.50

# ── WAV reader ────────────────────────────────────────────────────────────────

def read_wav(path):
    with wave.open(path, "rb") as wf:
        n_ch, sw, sr = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sw == 2:
        s = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    elif sw == 4:
        s = np.frombuffer(raw, dtype=np.int32).astype(np.float64) / 2147483648.0
    else:
        raise ValueError(f"Unsupported sample width {sw}")
    if n_ch > 1:
        s = s[::n_ch]
    return s, sr

# ── DSP primitives ────────────────────────────────────────────────────────────

def resample_linear(sig, from_sr, to_sr):
    if from_sr == to_sr:
        return sig
    new_len = int(len(sig) * to_sr / from_sr)
    return np.interp(np.linspace(0, 1, new_len), np.linspace(0, 1, len(sig)), sig)

def normalize(sig):
    sig = sig - np.mean(sig)
    peak = np.max(np.abs(sig))
    return sig / peak if peak > 0 else sig

def bandpass_filter(sig, low, high, fs, order=5):
    nyq = 0.5 * fs
    b, a = butter(order, [low / nyq, high / nyq], btype="band")
    return lfilter(b, a, sig)

def mel_filterbank(n_mels, n_fft, fs, fmin, fmax):
    n_freqs = n_fft // 2 + 1
    mel_min = 2595 * np.log10(1 + fmin / 700)
    mel_max = 2595 * np.log10(1 + fmax / 700)
    mel_pts = np.linspace(mel_min, mel_max, n_mels + 2)
    hz_pts  = 700 * (10 ** (mel_pts / 2595) - 1)
    bins    = np.floor((n_fft + 1) * hz_pts / fs).astype(int)
    fb      = np.zeros((n_mels, n_freqs))
    idx     = np.arange(n_freqs)
    for i in range(n_mels):
        l, c, r = bins[i], bins[i+1], bins[i+2]
        if c > l:
            m = (idx >= l) & (idx < c);  fb[i, m] = (idx[m] - l) / (c - l)
        if r > c:
            m = (idx >= c) & (idx <= r); fb[i, m] = (r - idx[m]) / (r - c)
    return fb

def compute_mel(sig, target_len):
    if len(sig) < target_len:
        sig = np.pad(sig, (0, target_len - len(sig)))
    else:
        sig = sig[:target_len]

    _, _, Zxx  = scipy_stft(sig, fs=HEART_FS, nperseg=N_FFT,
                             noverlap=N_FFT - HOP, boundary=None, padded=False)
    power      = np.abs(Zxx) ** 2
    fb         = mel_filterbank(N_MELS, N_FFT, HEART_FS, FMIN, FMAX)
    mel_spec   = np.log(fb @ power + 1e-9)
    std        = mel_spec.std()
    mel_spec   = (mel_spec - mel_spec.mean()) / std if std > 1e-6 else mel_spec - mel_spec.mean()

    delta          = np.empty_like(mel_spec)
    delta[:, 1:-1] = (mel_spec[:, 2:] - mel_spec[:, :-2]) / 2.0
    delta[:, 0]    = mel_spec[:, 1]  - mel_spec[:, 0]
    delta[:, -1]   = mel_spec[:, -1] - mel_spec[:, -2]

    return np.stack([mel_spec, delta], axis=0).astype(np.float32)

# ── Pipelines ─────────────────────────────────────────────────────────────────

def pipeline_python(sig, native_sr):
    """Python reference — exact match to cnn_score_record in heart.py."""
    sig = resample_linear(sig, native_sr, HEART_FS)
    sig = sig[:TARGET_40000]                         # trim only, no pad here
    sig = normalize(sig)
    sig = bandpass_filter(sig, FMIN, FMAX, HEART_FS, FILTER_ORDER)
    return compute_mel(sig, TARGET_40000)

def pipeline_kotlin(sig, native_sr):
    """Kotlin-equivalent — matches MelSpectrogram.fromPcm after order fix."""
    sig = resample_linear(sig, native_sr, HEART_FS)
    # pad/trim to 40960 (= (157-1)*256+1024), giving exactly 157 STFT frames
    if len(sig) < TARGET_40960:
        sig = np.pad(sig, (0, TARGET_40960 - len(sig)))
    else:
        sig = sig[:TARGET_40960]
    sig = normalize(sig)
    sig = bandpass_filter(sig, FMIN, FMAX, HEART_FS, FILTER_ORDER)
    return compute_mel(sig, TARGET_40960)

# ── Inference ─────────────────────────────────────────────────────────────────

def infer(model, mel):
    x = torch.from_numpy(mel[np.newaxis]).float()
    model.eval()
    with torch.no_grad():
        logits = model(x).cpu().numpy().reshape(-1)
    p = 1 / (1 + np.exp(-logits))
    return {
        "abnormal":  float(p[0]),
        "systolic":  float(p[1]),
        "diastolic": float(p[2]),
        "decision":  "refer" if (p[0] >= THR_ABNORMAL or p[2] >= THR_DIASTOLIC)
                     else "normal",
    }

def stat_line(arr):
    return f"shape={arr.shape}  mean={arr.mean():.4f}  std={arr.std():.4f}  min={arr.min():.4f}  max={arr.max():.4f}"

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    if not os.path.exists(MODEL_PT):
        sys.exit(f"Model not found: {MODEL_PT}")
    model = torch.jit.load(MODEL_PT, map_location="cpu")
    print(f"Model loaded: {MODEL_PT}\n")

    for name, wav_path in TEST_WAVS.items():
        if not os.path.exists(wav_path):
            print(f"[{name}] WAV not found: {wav_path}  — skipping\n")
            continue

        sig, native_sr = read_wav(wav_path)
        print(f"{'='*62}")
        print(f"{name}  |  {native_sr} Hz  |  {len(sig)} samples  "
              f"({len(sig)/native_sr:.1f}s)")
        print(f"{'='*62}")

        mel_a = pipeline_python(sig, native_sr)
        p_a   = infer(model, mel_a)
        print(f"Pipeline A (Python ref, target_len=40000):")
        print(f"  {stat_line(mel_a)}")
        print(f"  abnormal={p_a['abnormal']:.3f}  systolic={p_a['systolic']:.3f}"
              f"  diastolic={p_a['diastolic']:.3f}  → {p_a['decision']}")

        mel_b = pipeline_kotlin(sig, native_sr)
        p_b   = infer(model, mel_b)
        print(f"Pipeline B (Kotlin-equiv, target_len=40960):")
        print(f"  {stat_line(mel_b)}")
        print(f"  abnormal={p_b['abnormal']:.3f}  systolic={p_b['systolic']:.3f}"
              f"  diastolic={p_b['diastolic']:.3f}  → {p_b['decision']}")

        print(f"Δ probability:")
        print(f"  abnormal  = {abs(p_a['abnormal']  - p_b['abnormal']):.4f}")
        print(f"  systolic  = {abs(p_a['systolic']  - p_b['systolic']):.4f}")
        print(f"  diastolic = {abs(p_a['diastolic'] - p_b['diastolic']):.4f}")
        agree = p_a['decision'] == p_b['decision']
        print(f"  Decisions match: {'YES ✓' if agree else 'NO — investigate!'}\n")


if __name__ == "__main__":
    main()
