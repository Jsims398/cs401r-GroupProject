## Output interpretation

Single-label 5-class softmax: pick the argmax. Recommend the model only reports a prediction when the top-class probability exceeds a confidence floor (e.g., 0.4) — below that, surface "uncertain, retake image."

## Recommended UX text per class

- **`AOM`** — Acute Otitis Media: "Possible acute middle-ear infection. Refer for clinical exam."
- **`COM`** — Chronic Otitis Media: "Possible chronic middle-ear infection. Refer for clinical exam."
- **`Cerumen`** — Ear wax / impaction: "Ear canal occluded by wax. Image may not reflect the eardrum. Consider removal before re-imaging."
- **`Myringosclerosis`** — Scarring on the tympanic membrane: "Tympanic-membrane scarring detected. Often benign, but discuss with a clinician."
- **`Normal`** — "No abnormality detected." Show with the standard disclaimer that a normal image does not rule out non-visible pathology.

## Image-capture guidance for the app

- Train users to fully insert the otoscope speculum and center the tympanic membrane in the frame. Off-center, partly-occluded, or out-of-focus images push the model toward `Cerumen` or unstable predictions.
- The model accepts a 224×224 RGB image with ImageNet normalization. The on-device capture pipeline should center-crop to a square before resizing.

## Caveats

- Trained on a mix of Chile/Figshare (880 images, 4 classes) + OCASD/Sumotosima (500 images, 5 classes). Dataset images are clinical otoscope captures with relatively clean lighting — phone-otoscope adapter images may differ in colorimetry and field of view.
