## What changed in v2.0

- Output went from `[1, 1]` (single abnormal logit) to `[1, 3]`. Heads are `[audible_abnormal, has_systolic_murmur, has_diastolic_murmur]`. Apply sigmoid per element.
- Sample rate: 2000 → 4000 Hz. Target samples: 20000 → 40000 (still 10 s).
- Bandpass widened: 25–400 Hz → 50–800 Hz, so high-pitched blowing MR / AR regurgitation murmurs are no longer clipped.
- STFT scaled: `n_fft` 512 → 1024, `hop_length` 128 → 256. The spectrogram input shape stays `[1, 2, 64, 157]`, so the on-device preprocessing class only needs constant changes, not a layout change.
- Training data: PhysioNet 2016 (adult) + CirCor 2022 (pediatric) + Yaseen 2018 (MR/MS/AS/MVP/Normal clips).

## RHD honest limit (must show in UX)

The model screens for **audible** rheumatic heart disease only. About 28% of the clinically-abnormal pediatric patients in CirCor have no audible murmur — they were caught by echocardiography. Phonocardiogram-based models can never detect those cases. The WHF 2012 RHD diagnostic criteria are echo-based for the same reason.

The app **must** display a disclaimer along the lines of:

> "A normal result does not rule out subclinical RHD. Echocardiography remains the gold standard. Use this screen as a triage aid, not a diagnosis."

## Recommended UX text per head

- **`audible_abnormal` ≥ threshold:** "Possible abnormality detected — clinician review recommended."
- **`has_systolic_murmur` ≥ threshold** (especially when `audible_abnormal` also fires): "Audible systolic murmur — consider mitral regurgitation, especially if best heard at the apex."
- **`has_diastolic_murmur` ≥ threshold:** treat as a high-priority flag. "Diastolic murmur — diastolic murmurs are nearly always pathologic in children; consider RHD and refer for echo."

## Production hardware notes

Capture chain at time of writing: 3D-printed stethoscope head + standard diaphragm + AudioMoth USB Microphone (Knowles SPM0408 MEMS, 48 Hz hardware HPF, response flat below 2 kHz, ±4 dB unit-to-unit). Configure each AudioMoth to record at **8 kHz** — the model downsamples internally to its expected 4 kHz target. Training already includes EQ augmentation that simulates ±4 dB unit variation and stethoscope-coupler coloration, but a one-time sine-sweep calibration of the assembled rig is still on the TODO list (see repo `README.md`).
