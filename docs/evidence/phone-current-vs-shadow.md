# On-phone test set: current vs shadow (TO FILL IN, USER STEP)

Run after USER STEP 3 of [../e2e-ml-pipeline.md](../e2e-ml-pipeline.md), when the phone holds
both the current model and the shadow. Purpose: show that the shadow behaves on the device as it
did in the pipeline's Evaluate step (same ONNX file, same thresholds from the spec), before any
clinician label counts toward the trial.

**Do not label these exams in Clinician mode:** a label on an exam with a shadow result counts
toward the live trial. Record results from the app's result screen and logs only.

| | |
|---|---|
| Date | |
| App build (commit) | |
| Device / emulator image | |
| Modality | heart |
| Current version (sha256 prefix) | |
| Shadow version (sha256 prefix) | |
| Test set used | e.g. the app's bundled sample recordings, N = |

## Pipeline numbers to compare against (server-side, held-out test split)

From [ml-gate-2026-12-11.md](ml-gate-2026-12-11.md), heart (n = 931, 185 abnormal):

| Metric | Current (`baseline-1`) | Shadow (v2 candidate) |
|---|---|---|
| sensitivity | 0.6595 | 0.8000 |
| specificity | 0.8861 | 0.8713 |
| ROC-AUC | 0.8716 | 0.9114 |

## On-phone results

| Recording | Truth | Current label (score) | Shadow label (score) | Agree? |
|---|---|---|---|---|
| | | | | |

| Summary | Current | Shadow |
|---|---|---|
| correct / N | | |
| inference time per exam (ms, from logcat) | | |
| exams where the two disagree | | |

Expected: the shadow flags more abnormal recordings (higher sensitivity), at about the same rate of
false referrals.
