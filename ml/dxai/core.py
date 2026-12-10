"""Shared utilities for DxAI diagnostic classifiers.

Contains the unified CNN model, mel spectrogram computation, data augmentation,
training loop, and model export — used by sound and image classifiers.

Dependencies: numpy, scipy, torch (PyTorch).
Optional: onnx (for export validation).
"""

import json
import os
import functools
import wave

# All data directories are relative to these roots (docs/architecture.md §5 C1).
# Set DXAI_DATA_ROOT / DXAI_OUTPUT_DIR (SageMaker jobs do); otherwise they default to
# ./data and ./DxAI_models under the current directory, so local runs from the repo root work.
PROJECT_ROOT = os.environ.get("DXAI_PROJECT_ROOT", os.getcwd())
DATA_ROOT    = os.environ.get("DXAI_DATA_ROOT", os.path.join(PROJECT_ROOT, "data"))
MODEL_ROOT   = os.environ.get("DXAI_OUTPUT_DIR", os.path.join(PROJECT_ROOT, "DxAI_models"))

import numpy as np
from scipy.signal import butter, lfilter, stft as scipy_stft
import torch
import torch.nn as nn
from torch.utils.data import Dataset


# ============================================================
# Signal Processing
# ============================================================

def normalize_signal(sig):
    """Remove DC offset and scale to [-1, 1].

    This is applied before bandpass filtering so the filter operates
    on a zero-centered, unit-amplitude signal regardless of recording gain.
    """
    sig = sig - np.mean(sig)
    peak = np.max(np.abs(sig))
    if peak > 0:
        sig = sig / peak
    return sig


def butter_bandpass_filter(data, lowcut, highcut, fs, order=5):
    """Apply a Butterworth IIR bandpass filter.

    Args:
        data: 1-D signal array.
        lowcut/highcut: passband edges in Hz.
        fs: sample rate in Hz.
        order: filter order (default 5 for heart, 4 for lung).
    """
    nyq = 0.5 * fs
    b, a = butter(order, [lowcut / nyq, highcut / nyq], btype='band')
    return lfilter(b, a, data)


def resample_signal(signal, orig_sr, target_sr):
    """Resample via linear interpolation.

    Good enough for the moderate ratios we encounter (e.g. 4000->16000 Hz).
    For production, consider polyphase resampling (scipy.signal.resample_poly).
    """
    if orig_sr == target_sr:
        return signal
    new_len = int(len(signal) * target_sr / orig_sr)
    x_old = np.linspace(0, 1, len(signal))
    x_new = np.linspace(0, 1, new_len)
    return np.interp(x_new, x_old, signal)


def read_wav_raw(filepath):
    """Read a WAV file, return (float64 signal in [-1, 1], sample_rate).

    Supports 8, 16, 24, and 32-bit PCM. Multi-channel files are
    downmixed by taking the first channel only.
    """
    with wave.open(filepath, 'rb') as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    total_samples = n_frames * n_channels

    if sampwidth == 2:
        # 16-bit: direct numpy decode (faster than struct.unpack)
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float64)
        max_val = 32768.0
    elif sampwidth == 3:
        # 24-bit: no native numpy dtype, decode byte triplets
        raw_bytes = np.frombuffer(raw, dtype=np.uint8)
        raw_bytes = raw_bytes[:total_samples * 3].reshape(-1, 3)
        samples = (raw_bytes[:, 0].astype(np.int32)
                   | (raw_bytes[:, 1].astype(np.int32) << 8)
                   | (raw_bytes[:, 2].astype(np.int32) << 16))
        # Sign-extend: if bit 23 is set, value is negative
        samples[samples >= 0x800000] -= 0x1000000
        samples = samples.astype(np.float64)
        max_val = 8388608.0  # 2^23
    elif sampwidth == 4:
        samples = np.frombuffer(raw, dtype=np.int32).astype(np.float64)
        max_val = 2147483648.0  # 2^31
    elif sampwidth == 1:
        # 8-bit unsigned: 128 = silence
        samples = np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128
        max_val = 128.0
    else:
        raise ValueError(f"Unsupported sample width: {sampwidth} bytes")

    # Take first channel if multi-channel
    if n_channels > 1:
        samples = samples[::n_channels]

    return samples / max_val, sr


# ============================================================
# Mel Spectrogram
# ============================================================

def hz_to_mel(hz):
    """Convert frequency in Hz to mel scale (O'Shaughnessy formula)."""
    return 2595.0 * np.log10(1.0 + hz / 700.0)


def mel_to_hz(mel):
    """Convert mel scale back to Hz."""
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


@functools.lru_cache(maxsize=8)
def build_mel_filterbank(n_mels, n_fft, fs, fmin=25, fmax=400):
    """Build a triangular mel filterbank matrix: shape (n_mels, n_fft//2+1).

    Cached with lru_cache since heart and lung each call with fixed params
    thousands of times (once per spectrogram computation).

    Each row is a triangular filter centered on a mel-spaced frequency.
    Adjacent filters overlap so no frequency energy is lost.
    """
    n_freqs = n_fft // 2 + 1
    mel_min, mel_max = hz_to_mel(fmin), hz_to_mel(fmax)
    mel_points = np.linspace(mel_min, mel_max, n_mels + 2)
    hz_points = mel_to_hz(mel_points)
    bins = np.floor((n_fft + 1) * hz_points / fs).astype(int)

    # Vectorized filterbank construction (avoids O(n_mels * n_freqs) Python loop)
    filterbank = np.zeros((n_mels, n_freqs))
    freq_idx = np.arange(n_freqs)
    for i in range(n_mels):
        left, center, right = bins[i], bins[i + 1], bins[i + 2]
        # Rising slope: left -> center
        if center > left:
            mask = (freq_idx >= left) & (freq_idx < center)
            filterbank[i, mask] = (freq_idx[mask] - left) / (center - left)
        # Falling slope: center -> right
        if right > center:
            mask = (freq_idx >= center) & (freq_idx <= right)
            filterbank[i, mask] = (right - freq_idx[mask]) / (right - center)

    return filterbank


def compute_mel_spectrogram(signal, fs, n_fft=512, hop_length=128, n_mels=64,
                            fmin=25, fmax=400, target_len=20000):
    """Compute a 2-channel log-mel spectrogram with delta features.

    Channel 0: log-mel spectrogram (static energy per mel band per frame)
    Channel 1: delta (first-order time derivative via central difference)
               — captures onset/offset dynamics of heart sounds and crackles.

    The signal is zero-padded or truncated to target_len before STFT so
    all spectrograms have identical time dimensions for batching.

    Returns: np.ndarray of shape (2, n_mels, T), dtype float32.
    """
    signal = np.nan_to_num(signal, nan=0.0)

    # Enforce fixed length for uniform tensor shapes
    if len(signal) < target_len:
        signal = np.pad(signal, (0, target_len - len(signal)))
    else:
        signal = signal[:target_len]

    # Short-Time Fourier Transform
    _, _, Zxx = scipy_stft(signal, fs=fs, nperseg=n_fft,
                           noverlap=n_fft - hop_length,
                           boundary=None, padded=False)
    power = np.abs(Zxx) ** 2

    # Apply mel filterbank (cached — no recomputation overhead)
    mel_fb = build_mel_filterbank(n_mels, n_fft, fs, fmin, fmax)
    mel_spec = mel_fb @ power

    # Log compression with floor to avoid log(0)
    mel_spec = np.log(mel_spec + 1e-9)

    # Per-spectrogram z-normalization so the model is gain-invariant
    mean, std = mel_spec.mean(), mel_spec.std()
    mel_spec = (mel_spec - mean) / std if std > 1e-6 else mel_spec - mean

    # Delta features: central difference (forward/backward at boundaries)
    delta = np.empty_like(mel_spec)
    delta[:, 1:-1] = (mel_spec[:, 2:] - mel_spec[:, :-2]) / 2.0
    delta[:, 0] = mel_spec[:, 1] - mel_spec[:, 0]
    delta[:, -1] = mel_spec[:, -1] - mel_spec[:, -2]

    return np.stack([mel_spec, delta], axis=0).astype(np.float32)


# ============================================================
# Data Augmentation
# ============================================================

def spec_augment(mel, p=0.5):
    """SpecAugment-style data augmentation on a (C, n_mels, T) spectrogram.

    Five independent transforms, each applied with probability p:
      1. Time masking  — zero out 1-2 vertical strips (simulates missing frames)
      2. Freq masking  — zero out a horizontal band (forces learning across bands)
      3. Gaussian noise — mild additive noise for robustness
      4. Time shift    — circular roll to simulate alignment variation
      5. Hardware EQ   — random spectral tilt + 0-2 resonances on the
                         static log-mel channel, to harden the model
                         against microphone / chest-piece transfer-function
                         variability (e.g., AudioMoth ±4 dB unit-to-unit,
                         3D-printed coupler + diaphragm coloration).

    All channels are augmented identically for transforms 1-4. Transform 5
    is applied only to channel 0 (static log-mel): the delta channel is
    invariant to additive frequency-dependent offsets in log space, so
    leaving it alone reflects the true physics — EQ shifts the static
    spectrum but not its temporal derivative.
    """
    n_mels_dim, T = mel.shape[-2], mel.shape[-1]

    # Time masking: 1-2 blocks, each up to 15 frames wide
    if np.random.rand() < p:
        for _ in range(np.random.randint(1, 3)):
            width = np.random.randint(1, min(16, T // 4))
            start = np.random.randint(0, T - width)
            mel[..., start:start + width] = 0.0

    # Frequency masking: 1 block, up to 8 mel bins
    if np.random.rand() < p:
        width = np.random.randint(1, min(9, n_mels_dim // 4))
        start = np.random.randint(0, n_mels_dim - width)
        mel[..., start:start + width, :] = 0.0

    # Additive Gaussian noise (sigma=0.01)
    if np.random.rand() < p:
        mel = mel + np.random.randn(*mel.shape).astype(np.float32) * 0.01

    # Circular time shift (+/- 20 frames)
    if np.random.rand() < p:
        shift = np.random.randint(-20, 21)
        mel = np.roll(mel, shift, axis=-1)

    # Hardware-EQ augmentation: random spectral tilt + 0-2 narrow
    # resonances. Magnitudes are in dB; we convert to the natural-log
    # domain that the spectrogram lives in (ln(10)/10 ~ 0.2303 per dB).
    if mel.shape[0] >= 1 and np.random.rand() < p:
        bins = np.arange(n_mels_dim, dtype=np.float32)
        # Linear tilt across the mel axis: -tilt..+tilt dB end-to-end.
        tilt_db = np.random.uniform(-4.0, 4.0)
        gain_db = tilt_db * (bins / max(n_mels_dim - 1, 1) * 2.0 - 1.0)
        # 0-2 random gentle resonance peaks/notches.
        for _ in range(np.random.randint(0, 3)):
            center = np.random.uniform(0, n_mels_dim - 1)
            amp_db = np.random.uniform(-2.0, 2.0)
            bw = np.random.uniform(2.0, 5.0)
            gain_db = gain_db + amp_db * np.exp(
                -0.5 * ((bins - center) / bw) ** 2)
        gain_log = (gain_db * (np.log(10.0) / 10.0)).astype(np.float32)
        # Apply to channel 0 only; delta channel is invariant by construction.
        mel[0] = mel[0] + gain_log[:, np.newaxis]

    return mel


# ============================================================
# Dataset
# ============================================================

class SoundDataset(Dataset):
    """Generic PyTorch dataset for sound classification spectrograms.

    Works with both scalar labels (heart: float32) and vector labels
    (lung: float32 shape (2,) for multi-label). Augmentation is applied
    on-the-fly during training only.
    """

    def __init__(self, spectrograms, labels, augment=False):
        self.X = spectrograms  # (N, C, n_mels, T) float32
        self.y = labels        # (N,) or (N, 2) float32
        self.augment = augment

    def __len__(self):
        return len(self.y)

    def __getitem__(self, idx):
        x = self.X[idx].copy()  # copy so augmentation doesn't corrupt cache
        if self.augment:
            x = spec_augment(x)
        return torch.from_numpy(x), torch.as_tensor(self.y[idx])


# ============================================================
# Model
# ============================================================

class SoundCNN(nn.Module):
    """4-block CNN for sound classification.

    Architecture:
        4x [Conv2d(3x3, pad=1) -> BatchNorm -> ReLU -> MaxPool(2x2)]
        -> AdaptiveAvgPool(1x1) -> Dropout -> Linear

    Each pooling halves both spatial dims, so after 4 blocks:
        (C, H, W) -> (128, H/16, W/16) -> global avg pool -> (128,)

    Args:
        in_channels: number of input channels (2 = mel + delta).
        num_outputs: 1 for binary heart classification (output is squeezed
                     to scalar logit), 2 for multi-label lung (crackle, wheeze).
        drop_clf: dropout probability before the final linear layer.
    """

    def __init__(self, in_channels=2, num_outputs=1, drop_clf=0.5):
        super().__init__()
        self.num_outputs = num_outputs

        def block(in_c, out_c):
            return nn.Sequential(
                nn.Conv2d(in_c, out_c, 3, padding=1),
                nn.BatchNorm2d(out_c),
                nn.ReLU(inplace=True),
                nn.MaxPool2d(2),
            )

        self.features = nn.Sequential(
            block(in_channels, 16),   # -> (16, H/2, W/2)
            block(16, 32),            # -> (32, H/4, W/4)
            block(32, 64),            # -> (64, H/8, W/8)
            block(64, 128),           # -> (128, H/16, W/16)
        )
        self.classifier = nn.Sequential(
            nn.AdaptiveAvgPool2d(1),  # -> (128, 1, 1)
            nn.Flatten(),             # -> (128,)
            nn.Dropout(drop_clf),
            nn.Linear(128, num_outputs),
        )

    def forward(self, x):
        x = self.features(x)
        out = self.classifier(x)
        # For binary: squeeze trailing dim so output is (batch,) not (batch,1)
        # This matches BCEWithLogitsLoss's expected shape for scalar targets
        if self.num_outputs == 1:
            return out.squeeze(-1)
        return out


# ============================================================
# Training
# ============================================================

def select_device():
    """Select best available compute device: MPS (Apple Silicon) > CUDA > CPU."""
    if torch.backends.mps.is_available():
        return torch.device('mps')
    elif torch.cuda.is_available():
        return torch.device('cuda')
    return torch.device('cpu')


def train_model(model, train_loader, val_loader, criterion, device,
                max_epochs=120, lr=1e-3, patience=25, min_epochs=30,
                val_report_fn=None, title='CNN Training Progress'):
    """Unified training loop with early stopping and learning rate scheduling.

    Early stopping only activates after min_epochs to prevent selecting a
    model that got lucky on a validation dip before convergence.

    Args:
        model: nn.Module already moved to device.
        train_loader, val_loader: DataLoaders (train should use sampler for balance).
        criterion: loss function (BCEWithLogitsLoss for both heart and lung).
        device: torch.device for tensors.
        val_report_fn: optional callable(model, val_loader, device) -> str
            for printing per-epoch validation metrics (e.g. sensitivity/specificity).
        title: label for log output.

    Returns:
        (train_losses, val_losses, best_epoch) — lists of per-epoch losses
        and the 1-indexed epoch of the best checkpoint.
    """
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, patience=8, factor=0.5)

    train_losses, val_losses = [], []
    best_val_loss = float('inf')
    best_epoch = 0
    best_state = None
    wait = 0

    for epoch in range(max_epochs):
        # --- Training pass ---
        model.train()
        epoch_loss = 0.0
        n_samples = 0
        for batch in train_loader:
            # (x, y) or (x, y, mask): a mask is passed on to the criterion
            # (heart's MaskedBCEWithLogitsLoss).
            X_batch, y_batch, *extra = [t.to(device) for t in batch]
            # set_to_none=True avoids a memset to zero, slightly faster
            optimizer.zero_grad(set_to_none=True)
            loss = criterion(model(X_batch), y_batch, *extra)
            loss.backward()
            optimizer.step()
            epoch_loss += loss.item() * len(y_batch)
            n_samples += len(y_batch)
        train_losses.append(epoch_loss / n_samples)

        # --- Validation pass ---
        model.eval()
        val_loss = 0.0
        val_n = 0
        with torch.no_grad():
            for batch in val_loader:
                X_batch, y_batch, *extra = [t.to(device) for t in batch]
                val_loss += criterion(model(X_batch), y_batch, *extra).item() * len(y_batch)
                val_n += len(y_batch)
        val_losses.append(val_loss / val_n)
        scheduler.step(val_losses[-1])

        # --- Early stopping (only after min_epochs) ---
        if epoch + 1 >= min_epochs and val_losses[-1] < best_val_loss:
            best_val_loss = val_losses[-1]
            best_epoch = epoch + 1
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
            wait = 0
        elif epoch + 1 >= min_epochs:
            wait += 1

        # --- Logging (every 5 epochs + whenever we find a new best) ---
        if (epoch + 1) % 5 == 0 or (epoch + 1 >= min_epochs and wait == 0):
            lr_now = optimizer.param_groups[0]['lr']
            marker = " *" if (epoch + 1 >= min_epochs and wait == 0) else ""
            extra = ""
            if val_report_fn is not None:
                extra = "  " + val_report_fn(model, val_loader, device)
            print(f"  Epoch {epoch+1:3d}/{max_epochs}  "
                  f"loss={train_losses[-1]:.4f}/{val_losses[-1]:.4f}"
                  f"{extra}  lr={lr_now:.1e}{marker}")

        if epoch + 1 >= min_epochs and wait >= patience:
            print(f"\nEarly stopping at epoch {epoch+1} "
                  f"(no improvement for {patience} epochs)")
            break

    # Restore the best checkpoint
    model.load_state_dict(best_state)
    model.to(device)
    print(f"Restored best model from epoch {best_epoch} "
          f"(val_loss={best_val_loss:.4f})")

    return train_losses, val_losses, best_epoch


def plot_loss_curves(train_losses, val_losses, best_epoch, min_epochs=30,
                     title='CNN Training Progress'):
    """Plot training vs validation loss curves with best-epoch marker."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(train_losses, label='Train loss', color='#2980b9')
    ax.plot(val_losses, label='Val loss', color='#e74c3c')
    ax.axvline(best_epoch - 1, color='#27ae60', ls='--', alpha=0.7,
               label=f'Best epoch ({best_epoch})')
    if min_epochs > 1:
        ax.axvline(min_epochs - 1, color='#95a5a6', ls=':', alpha=0.5,
                   label=f'Min epochs ({min_epochs})')
    ax.set_xlabel('Epoch')
    ax.set_ylabel('Loss')
    ax.set_title(title)
    ax.legend()
    ax.grid(alpha=0.3)
    plt.tight_layout()
    plt.show()


# ============================================================
# Model Export
# ============================================================

def export_model(model, dummy_input, export_dir, model_spec, model_name='sound_cnn',
                  input_names=None, output_names=None):
    """Export a trained model for mobile deployment.

    Produces four files:
      - {model_name}.pt          TorchScript (traced) for PyTorch Mobile
      - {model_name}.onnx        ONNX for TFLite/CoreML conversion
      - {model_name}_weights.pth Raw state dict
      - {model_name}_spec.json   Full architecture + preprocessing spec

    The model is temporarily moved to CPU for export, then left on CPU.
    The caller should move it back to the training device if needed.

    Note: model_spec is NOT mutated — a copy is made before adding 'files'.
    """
    if input_names is None:
        input_names = ['spectrogram']
    if output_names is None:
        output_names = ['logit']
    os.makedirs(export_dir, exist_ok=True)
    model.eval()
    model_cpu = model.cpu()

    # --- TorchScript (traced) ---
    traced = torch.jit.trace(model_cpu, dummy_input)
    ts_path = os.path.join(export_dir, f'{model_name}.pt')
    traced.save(ts_path)
    print(f"TorchScript saved: {ts_path} "
          f"({os.path.getsize(ts_path) / 1024:.0f} KB)")

    # --- ONNX ---
    onnx_path = os.path.join(export_dir, f'{model_name}.onnx')
    dynamic_axes = {n: {0: 'batch'} for n in input_names + output_names}
    torch.onnx.export(
        model_cpu, dummy_input, onnx_path,
        input_names=input_names,
        output_names=output_names,
        dynamic_axes=dynamic_axes,
        # The TorchScript exporter: one self-contained .onnx, as the shipped models are. PyTorch
        # 2.9+ defaults to the dynamo exporter (needs onnxscript, may write a .onnx.data file).
        dynamo=False,
    )
    try:
        import onnx
        onnx.checker.check_model(onnx.load(onnx_path))
    except ImportError:
        print("  (onnx package not installed, skipping validation)")
    print(f"ONNX saved: {onnx_path} "
          f"({os.path.getsize(onnx_path) / 1024:.0f} KB)")

    # --- Raw weights ---
    weights_path = os.path.join(export_dir, f'{model_name}_weights.pth')
    torch.save(model_cpu.state_dict(), weights_path)
    print(f"Weights saved: {weights_path}")

    # --- Model spec JSON (copy to avoid mutating caller's dict) ---
    spec_out = {**model_spec, 'files': {
        'torchscript': f'{model_name}.pt',
        'onnx': f'{model_name}.onnx',
        'weights': f'{model_name}_weights.pth',
        'spec': f'{model_name}_spec.json',
    }}
    spec_path = os.path.join(export_dir, f'{model_name}_spec.json')
    with open(spec_path, 'w') as f:
        json.dump(spec_out, f, indent=2)
    print(f"Model spec saved: {spec_path}")

    return export_dir


# ============================================================
# Model Loading from Spec (for deployment / demo)
# ============================================================

def build_model_from_spec(spec):
    """Reconstruct a SoundCNN from a model_spec.json description.

    Parses the human-readable architecture block strings to determine
    layer configurations. This mirrors what the mobile apps would do
    in their native language (Kotlin/Swift).
    """
    arch = spec['architecture']

    # Parse each feature block: "Conv2d(in,out,k,pad=p) -> BN -> ReLU -> MaxPool"
    feature_layers = []
    for block_info in arch['blocks']:
        layer_str = block_info['layers']
        conv_part = layer_str.split(' -> ')[0]  # "Conv2d(2,16,3,pad=1)"
        params = conv_part.split('(')[1].rstrip(')')
        parts = [p.strip() for p in params.split(',')]
        in_c = int(parts[0])
        out_c = int(parts[1])
        kernel = int(parts[2])
        padding = int(parts[3].split('=')[1]) if 'pad=' in parts[3] else 0

        feature_layers.append(nn.Sequential(
            nn.Conv2d(in_c, out_c, kernel, padding=padding),
            nn.BatchNorm2d(out_c),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(2),
        ))

    # Parse classifier: "AdaptiveAvgPool2d(1) -> Flatten -> Dropout(p) -> Linear(in, out)"
    clf_str = arch['classifier']
    dropout_part = [p for p in clf_str.split(' -> ') if 'Dropout' in p][0]
    drop_p = float(dropout_part.split('(')[1].rstrip(')'))
    linear_part = [p for p in clf_str.split(' -> ') if 'Linear' in p][0]
    linear_params = linear_part.split('(')[1].rstrip(')')
    in_features = int(linear_params.split(',')[0])
    out_features = int(linear_params.split(',')[1])

    # Build model with same forward() semantics as SoundCNN
    model = SoundCNN(in_channels=feature_layers[0][0].in_channels,
                     num_outputs=out_features, drop_clf=drop_p)
    # Replace features with the parsed layers (handles any future architecture changes)
    model.features = nn.Sequential(*feature_layers)
    model.classifier = nn.Sequential(
        nn.AdaptiveAvgPool2d(1),
        nn.Flatten(),
        nn.Dropout(drop_p),
        nn.Linear(in_features, out_features),
    )
    return model


def build_preprocessor_from_spec(spec):
    """Build a preprocessing function from a model spec JSON.

    Returns a callable: preprocess(signal, fs) -> torch.Tensor of shape (1, C, H, W).

    This reconstructs the full pipeline (normalize -> bandpass -> mel spectrogram)
    from the spec alone, so the mobile app can replicate inference exactly.
    """
    audio_spec = spec['audio_preprocessing']
    spect_params = spec['spectrogram']['params']

    target_sr = audio_spec['expected_sample_rate_hz']
    target_samples = audio_spec['target_samples']

    # Extract bandpass filter config from preprocessing steps
    bp = next(s for s in audio_spec['steps'] if s['name'] == 'bandpass_filter')
    bp_low = bp['params']['lowcut_hz']
    bp_high = bp['params']['highcut_hz']
    bp_order = bp['params']['order']

    # Extract spectrogram params
    n_fft = spect_params['n_fft']
    hop_length = spect_params['hop_length']
    n_mels = spect_params['n_mels']
    fmin = spect_params['fmin_hz']
    fmax = spect_params['fmax_hz']

    def preprocess(signal, fs):
        """Full preprocessing: raw audio -> model-ready (1, 2, n_mels, T) tensor."""
        # Step 1: Clean NaNs
        signal = np.nan_to_num(signal, nan=0.0)
        # Step 2: Normalize
        signal = normalize_signal(signal)
        # Step 3: Bandpass filter
        signal = butter_bandpass_filter(signal, bp_low, bp_high, fs, order=bp_order)
        # Step 4: Compute 2-channel mel spectrogram (uses cached filterbank)
        mel = compute_mel_spectrogram(
            signal, fs, n_fft=n_fft, hop_length=hop_length,
            n_mels=n_mels, fmin=fmin, fmax=fmax, target_len=target_samples)
        # Add batch dimension: (2, H, W) -> (1, 2, H, W)
        return torch.from_numpy(mel[np.newaxis]).float()

    return preprocess
