## Output interpretation

Single-label 7-class softmax. The classes are heavily imbalanced in training (NV ≈ 67%), so model probabilities are not well-calibrated as-is — treat them as **rankings**, not as true probabilities. Surface the top 1–2 classes plus the model's confidence, and always recommend dermatologist follow-up for any non-NV prediction.

## Recommended UX text per class

- **`AKIEC`** — Actinic keratosis / intraepithelial carcinoma: "Possible pre-cancerous lesion. Dermatologist review recommended."
- **`BCC`** — Basal cell carcinoma: "Possible skin cancer. Dermatologist review recommended."
- **`BKL`** — Benign keratosis-like lesion: "Likely benign keratosis. Have any new or changing lesion checked."
- **`DF`** — Dermatofibroma: "Likely benign dermatofibroma."
- **`MEL`** — Melanoma: "**Possible melanoma. Urgent dermatologist review recommended.**"
- **`NV`** — Melanocytic nevus (mole): "Likely benign nevus." Add the standard "monitor for change" message (ABCDE: asymmetry, border, color, diameter, evolution).
- **`VASC`** — Vascular lesion: "Likely vascular lesion."

## Image-capture guidance for the app

- The training data is dermoscopy (polarized, contact, magnified) — phone-camera macro photos will have a domain gap and the model's calibration will degrade. Until fine-tuning data is collected, label phone-camera outputs as "research preview" and require a dermoscopy attachment for production use.
- Single lesion centered in the frame, even lighting, no glare. Hair shadowing significantly perturbs predictions.

## Honest limit (must show in UX)

> "This screen is a triage aid, not a diagnosis. Any non-benign prediction — and any new or changing lesion — should be reviewed by a dermatologist. Melanoma can mimic benign nevi, especially in early stages."
