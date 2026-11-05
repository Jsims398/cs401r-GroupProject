# Mobile Implementation Handoff

This page is the one bookmark you need to keep the mobile app in sync
with the DxAI training repo. It tells you what to consume, what to
implement, how the contract is versioned, and what is on the roadmap
that will affect your code later.

If you only have time for one section right now, read **"Per-modality
contract"** below — that is the shape of every model you will load.

---

## What you are integrating

DxAI ships four trained classifiers, all exported in three formats:

| Modality | Task | Inputs | Heads / classes |
|---|---|---|---|
| **Heart** (v2.0) | Audible-RHD screen | 10 s mono PCG | 3 sigmoid heads: `audible_abnormal`, `has_systolic_murmur`, `has_diastolic_murmur` |
| **Lung** (v1.0) | Crackle/wheeze detector | ~4 s mono audio | 2 sigmoid heads: `has_crackle`, `has_wheeze` |
| **Ear** (v1.0) | Otoscope image classifier | 224×224 RGB image | 5-class softmax: AOM, Cerumen, COM, Myringosclerosis, Normal |
| **Skin** (v1.0) | Dermoscopy image classifier | 224×224 RGB image | 7-class softmax: AKIEC, BCC, BKL, DF, MEL, NV, VASC |

All four ship as **TorchScript (`.pt`)** for PyTorch Mobile / LibTorch
and **ONNX (`.onnx`)** for cross-runtime use (TFLite, CoreML, ONNX
Runtime). Pick one runtime per platform; you don't need both.

---

## File bundle you receive per model

Each modality is distributed as the contents of one `exported_*_model/`
directory. Every directory contains the same five files:

| File | Purpose | Source of truth? |
|---|---|---|
| `<name>.pt` | TorchScript module | — |
| `<name>.onnx` | ONNX export | — |
| `<name>_weights.pth` | Raw PyTorch `state_dict` (re-training only — you can ignore it) | — |
| `<name>_spec.json` | Preprocessing + decision spec | **Yes — read this at app startup** |
| `MOBILE.md` | Human-readable mirror of the spec plus appended prose notes | No (regenerated from the spec) |

`<name>` is `heart_sound_cnn`, `lung_sound_cnn`, `ear_cnn`, or `skin_cnn`.

The `exported_*_model/` directories are gitignored in the training repo
— you will not get them with `git pull`. They are distributed as
versioned bundles (see the next section).

---

## Distribution

Bundles are released as `dxai-models-YYYY-MM-DD.zip`, one file containing
all four `exported_*_model/` directories. The zip is treated as a
single unit: when you pull a new bundle you replace all four directories
at once. Mixing models from different bundles is not supported.

Watch for the bundle's release notes — they will call out which
modalities changed and whether the contract is backwards compatible.

The **prose** that goes into the app's user-facing strings lives in
this training repo under `docs/mobile/` and **is** in git. Pull
`docs/mobile/heart_notes.md`, `lung_notes.md`, `ear_notes.md`,
`skin_notes.md` regularly. They contain the per-class UX text,
disclaimers, and capture guidance you should be displaying.

---

## Per-modality contract

Read `<name>_spec.json` at app startup. Hardcode nothing — pull
sample rates, FFT sizes, thresholds, and class names from the spec.
The table below is the **current** state; the runtime values come from
the spec.

| Modality | Input tensor | Output tensor | Activation | Order |
|---|---|---|---|---|
| Heart | `[1, 2, 64, 157]` float32 | `[1, 3]` logits | **Sigmoid per element** | `[audible_abnormal, has_systolic_murmur, has_diastolic_murmur]` |
| Lung | `[1, 2, 64, 309]` float32 | `[1, 2]` logits | **Sigmoid per element** | `[has_crackle, has_wheeze]` |
| Ear | `[1, 3, 224, 224]` float32 | `[1, 5]` logits | **Softmax**, then argmax | `[AOM, Cerumen, COM, Myringosclerosis, Normal]` |
| Skin | `[1, 3, 224, 224]` float32 | `[1, 7]` logits | **Softmax**, then argmax | `[AKIEC, BCC, BKL, DF, MEL, NV, VASC]` |

Things that trip people up:

- **Logits, not probabilities.** The model emits raw logits. Apply
  the activation yourself.
- **Multi-label sound models use sigmoid per head, not softmax.** The
  heart and lung outputs can have multiple heads above threshold
  simultaneously (a patient can have both a systolic and diastolic
  murmur). Do not softmax their outputs together.
- **Image input is channels-first.** `[batch, 3, H, W]`, not
  `[batch, H, W, 3]`. Permute after normalization.
- **Float32 throughout.** WAV decoders often hand you Float64 / Int16
  buffers; convert before model input.

---

## Preprocessing — what you implement

The Python reference implementation lives in `dxai/core.py`
(`build_preprocessor_from_spec`, `compute_mel_spectrogram`) for sound
and `dxai/image_base.py` (`classify_image`) for image. Mirror these on
the device.

### Sound (heart, lung)

```
spec = readJSON("<name>_spec.json")

// 1. Capture mono WAV at whatever rate the device gives you.
audio = recordWav(durationSeconds = spec.audio_preprocessing.target_samples
                                  / spec.audio_preprocessing.expected_sample_rate_hz)

// 2. Resample.
samples = resample(audio,
                   targetRate = spec.audio_preprocessing.expected_sample_rate_hz)

// 3. Truncate or zero-pad to the exact sample count.
samples = trimOrZeroPad(samples,
                        length = spec.audio_preprocessing.target_samples)

// 4. Normalize: subtract mean, divide by peak absolute value.
samples = normalize(samples)

// 5. Butterworth bandpass (order 5 heart, order 4 lung — read from spec).
samples = butterworthBandpass(samples,
                              low  = spec.spectrogram.params.fmin_hz,
                              high = spec.spectrogram.params.fmax_hz,
                              order = 5)

// 6. Log-mel spectrogram (NATURAL log with floor 1e-9, not log10).
mel = logMelSpectrogram(samples,
                        nFft  = spec.spectrogram.params.n_fft,
                        hop   = spec.spectrogram.params.hop_length,
                        nMels = spec.spectrogram.params.n_mels,
                        fMin  = spec.spectrogram.params.fmin_hz,
                        fMax  = spec.spectrogram.params.fmax_hz)

// 7. Per-spectrogram zero-mean / unit-variance.
mel = perSpectrogramStandardize(mel)

// 8. Delta channel — central difference along the time axis;
//    forward difference at frame 0, backward at the last frame.
delta = centralDifferenceTime(mel)

// 9. Stack as float32 [batch, channels, mel_bands, time_frames].
input = stack([mel, delta]).reshape(spec.architecture.input_shape).asFloat32()

// 10. Run the model.
logits = model.run(input)

// 11. Sigmoid per element; flag per head against its threshold.
probs = sigmoid(logits[0])
for head, threshold in spec.inference.thresholds:
    if probs[index(head)] >= threshold:
        flag(head)
```

Mel filterbank formula (matches `build_mel_filterbank` in `core.py`):
`mel = 2595 * log10(1 + hz / 700)`, linear spacing in mel space,
triangular filters. Use any standard DSP library that implements
HTK-style mel filterbanks — the constants match.

**AudioMoth recipe (production hardware).** Configure each AudioMoth
to record at the **lowest sample rate that exceeds the model's
expected rate** — 8 kHz for heart, 32 kHz for lung — and let your
resampler do the rest. Recording at the AudioMoth's native 384 kHz and
then downsampling 96× is wasteful and gives no quality benefit at our
band.

### Image (ear, skin)

```
spec = readJSON("<name>_spec.json")
img  = loadRGB(imagePath)

// 1. Resize short edge to 256 (preserve aspect ratio).
img = resizeShortEdge(img, spec.image_preprocessing.resize)

// 2. Center-crop to 224x224.
img = centerCrop(img, spec.image_preprocessing.center_crop)

// 3. Convert to float32 in [0, 1].
img = toFloat32In01(img)

// 4. ImageNet normalization (mean/std from spec, do not hardcode).
img = normalize(img,
                mean = spec.image_preprocessing.normalization.mean,
                std  = spec.image_preprocessing.normalization.std)

// 5. Channels-first, batch dim, float32.
input = img.permute([C, H, W]).unsqueeze(0).asFloat32()

// 6. Softmax + argmax.
logits = model.run(input)
probs  = softmax(logits[0])
predIx = argMax(probs)
label  = spec.classes[predIx]
```

For skin and ear, surface the **top class plus its confidence**.
Probabilities are not well-calibrated — treat them as rankings, not
true probabilities. The `<name>_notes.md` file has the per-class UX
text you should be displaying.

---

## Spec JSON anatomy

The keys you will read from `<name>_spec.json` at runtime:

```
{
  "model_name":   "HeartSoundCNN",       // for logging / UI titles
  "version":      "2.0",                  // see "Versioning" below
  "task":         "multilabel_classification" | "multiclass_classification",
  "heads":        ["audible_abnormal", ...],   // sound multi-head only
  "classes":      ["AOM", "Cerumen", ...],     // image models
  "audio_preprocessing": { expected_sample_rate_hz, target_samples, steps:[...] },
  "image_preprocessing": { resize, center_crop, normalization:{mean, std} },
  "spectrogram":  { params:{ n_fft, hop_length, n_mels, fmin_hz, fmax_hz }, output_shape:[...] },
  "architecture": { input_shape, total_params, ... },                  // shape info
  "inference":    { output_type, output_shape, activation,
                    thresholds:{<head>: <value>} | threshold: <value>,
                    decision_rule, ... },
  "training_details": { datasets, optimizer, augmentation, ... }       // FYI, not load-bearing
}
```

The training-details block is informational only — your app does not
need it. The preprocessing and inference blocks are the contract.

---

## Versioning

`spec.version` is the contract version for the model. It is bumped
when the model's input or output shape changes, when a head is added
or removed, or when the preprocessing pipeline gains/loses a step.
Weight-only changes (light fine-tuning, re-training on more data) do
**not** bump the version.

Recommendation for the app:

```
let SUPPORTED_VERSIONS: [String: Set<String>] = [
    "HeartSoundCNN": ["2.0"],
    "LungSoundCNN":  ["1.0"],
    "EarCNN":        ["1.0"],
    "SkinCNN":       ["1.0"],
]

if spec.version not in SUPPORTED_VERSIONS[spec.model_name]:
    abort("Model bundle is newer than this app build. Please update.")
```

This catches the case where a user installs a bundle with a contract
your code doesn't know how to handle, before they hit a shape mismatch
mid-inference.

---

## Where UX prose lives

Two layers, in priority order:

1. **`docs/mobile/<modality>_notes.md`** in this repo. Hand-authored,
   versioned in git, pulled with the rest of the repo. Per-class user-
   facing strings, capture guidance, honest-limit disclaimers. **This
   is what the app should display.**
2. **`MOBILE.md`** inside each `exported_*_model/` bundle. Auto-
   generated from the spec at export time, with the notes file
   appended verbatim. Useful as a reference, but it's a derived
   artifact — don't edit it, edit the notes file in the repo.

For the heart model in particular, do not omit the RHD honest-limit
disclaimer. It is in `docs/mobile/heart_notes.md`. Roughly 28% of
clinically abnormal pediatric cases in the training data have no
audible murmur — phono-based screening cannot detect those. The app
must say so.

---

## Open TODOs that will affect your code later

From the project `README.md`, two follow-ups remain on the training
side. Both will hit the mobile app when they land:

1. **Stethoscope-head calibration sweep.** Once we measure the
   transfer function of the assembled 3D-printed coupler, we will
   either (a) add an inverse-filter step to the production
   preprocessing chain — in which case the spec JSON gains a new
   entry in `audio_preprocessing.steps` and your app picks it up
   automatically — or (b) fold the correction into training-time
   augmentation only, in which case nothing changes on your side.
   Either way you'll see a bundle release announcing it.
2. **Light fine-tuning on real captures.** Once we have ~50–100
   labeled recordings from the assembled rig per modality, the model
   weights will be updated. Pure `.pt` / `.onnx` replacement, no
   contract change, no app code change.

If we ever extend the heart model with a fourth head (for example a
location-aware "apical murmur" detector), `spec.version` will go to
3.0 and the output shape will change. Your version-check guard above
will catch it.

---

## Production hardware (FYI)

The deployment rig is a 3D-printed stethoscope head with a standard
diaphragm and one **AudioMoth USB Microphone** (Knowles SPM0408 MEMS;
configurable 8–384 kHz; 48 Hz hardware DC-blocking HPF; flat below 2
kHz, +7 dB peak above; ±4 dB unit-to-unit variation). Two physical
units = two independent mono stethoscopes (not stereo).

The training pipeline already includes hardware-EQ augmentation that
simulates ±4 dB unit variation and stethoscope-coupler frequency-
response coloration, so the trained model should be reasonably robust
to the production microphone chain even before the calibration sweep
above is done.

---

## Reference reading order

If you want to understand how the Python side does it before porting:

1. `dxai/core.py` — `compute_mel_spectrogram`,
   `build_preprocessor_from_spec`, `build_model_from_spec`,
   `read_wav_raw`, `resample_signal`, `butter_bandpass_filter`. These
   are the sound-side reference.
2. `dxai/image_base.py` — `build_image_transforms`, `classify_image`.
   These are the image-side reference.
3. `dxai/heart.py::cnn_score_record` — end-to-end single-record
   inference for the heart model. The cleanest example of the full
   capture-to-decision flow.
4. `dxai/mobile_doc.py` — what generates the per-bundle `MOBILE.md`,
   useful only if you want to see how the spec maps to documentation.

---

## Quick contact / change-log convention

When a new bundle drops, check in this order:

1. `MOBILE.md` in each modality's bundle — diff against the previous
   release to see what changed.
2. `spec.version` per model — if any major version moved, the contract
   has changed and you may need code work.
3. `docs/mobile/<modality>_notes.md` in this repo — pull the latest
   prose and update your UI strings.

If something in this document is wrong or out of date, raise it
against the training repo — this file lives at the repo root and is
updated as the contract evolves.
