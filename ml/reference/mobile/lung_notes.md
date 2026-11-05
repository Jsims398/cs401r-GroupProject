## Output interpretation

This is a **multi-label** model: the two logits are independent probabilities for `has_crackle` and `has_wheeze`. They may both be active (the "Both" class) or both quiet ("Normal"). Do not softmax the two together — apply sigmoid per element.

Derived 4-class label for UI display only:

| crackle | wheeze | Display label |
|:-:|:-:|---|
| 0 | 0 | Normal |
| 1 | 0 | Crackle |
| 0 | 1 | Wheeze |
| 1 | 1 | Both |

## Recommended UX text

- **`has_crackle` ≥ threshold:** "Crackles detected — consider pneumonia, pulmonary edema, or fibrosis depending on the clinical picture."
- **`has_wheeze` ≥ threshold:** "Wheeze detected — consider obstructive airway disease (asthma, COPD)."
- Both: "Mixed adventitious sounds detected — clinician review recommended."

## Production hardware notes

Capture chain at time of writing: 3D-printed stethoscope head + AudioMoth USB Microphone (Knowles SPM0408 MEMS). Configure the AudioMoth to record at **32 kHz** — the model downsamples internally to 16 kHz. The lung band (100–2000 Hz) is well inside the AudioMoth's flat response region and will not need additional filtering.

## Caveats

- The model is trained on the ICBHI 2017 dataset, which is biased toward known-pathological recordings. Real-world prevalence of crackle/wheeze in a screening population will be much lower than in the training data; calibrate the threshold accordingly for your deployment context.
- Recording must be at least 4 seconds long; the input window is 309 frames at 16 kHz.
