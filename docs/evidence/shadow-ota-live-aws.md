# Live AWS test: shadow model release, end to end

**Date:** 2026-12-10 · **Environment:** `dev` (AWS us-east-2) · **Branch:** `feat/shadow-release-aws`
**Phone:** Android emulator (Pixel 10 Pro image), debug build of the AI for Life app

This records the first run of the shadow model release on the real AWS dev environment,
following the earlier LocalStack runs (`shadow-ota-e2e.txt`) and the emulator run against
LocalStack (`shadow-ota-phone.md`). No API keys, download URLs, PINs or reviewer IDs appear here.

## What a shadow release is

A newly trained model ("shadow") is sent to phones alongside the model in use ("current").
Phones run both on every exam but only show the current model's result. When a clinician
labels the exam, the server compares both models against the label and keeps a running
score for that model pair. An ML engineer is emailed when the score is decisive, then
promotes the shadow (it becomes current) or retires it.

## 1. Deployment

| Step | Result |
|---|---|
| LocalStack end-to-end test before touching AWS | ALL PASS (34 checks) |
| `terraform plan` on both stacks (read-only) | nothing destroyed or replaced |
| Apply `dev-retrain` | 0 added, 3 changed, 0 destroyed: retrain publishing switched to shadow mode |
| Apply `dev` | 11 added, 6 changed, 0 destroyed: model-admin and daily-digest Lambdas created |

## 2. The test

| # | Step | Expected | Result |
|---|---|---|---|
| 1 | Publish a test skin shadow (live skin model repacked so its bytes differ) | `shadow.json` written, `current.json` untouched | PASS |
| 2 | Manifest API: current / shadow / invalid slot | 200 current `2026-12-04`, 200 shadow, 400 | PASS |
| 3 | Phone: check for models | downloads current + shadow | **FAIL, then PASS**: see finding A |
| 4 | Phone: skin exam | exam stores both versions | PASS: current `2026-12-04`, shadow `2026-12-10.99`, both said NV |
| 5 | Phone: clinician label (DF, confirmed) | label uploaded; server trial row counts it | PASS: row `2026-12-04#2026-12-10.99` opened with `both_wrong = 1` |
| 6 | Retire the shadow | `shadow.json` removed, trial closed, `current.json` unchanged | PASS: row and closed marker `retired`; current still `2026-12-04` |
| 7 | Phone: exam on the retired shadow before its next model check, then label | label stored but not counted | PASS: trial row unchanged |
| 8 | Phone: heart, lung, ear, skin exams with labels after the app fix | all upload, no freezes | PASS: 4 exams, 4 labels uploaded, no "not responding" |
| 9 | Lambda logs (ingest, manifest) | no errors | PASS: 0 errors or timeouts |

## 3. Findings and fixes

**A. The phone refused a shadow whose version name it did not recognise.**
The app only installs versions named `YYYY-MM-DD` or `YYYY-MM-DD.N`. The first test shadow
was named `2026-12-10-shadowtest`, which the server accepted but every phone silently
rejected. The retraining pipeline always uses dates, so real releases were not affected.
*Fix:* the model-admin Lambda and `publish-model.sh` now refuse any other name before
writing anything (commit `e783604`, deployed and checked live: the Lambda answered
"shadow version must be YYYY-MM-DD or YYYY-MM-DD.N").

**B. The app froze ("App not responding") during the first exam after a model update.**
The exam screens ran the model on the phone's UI thread. Loading a freshly downloaded
4 MB model there blocked the screen for about 45 seconds.
*Fix:* in the app repo (branch `fix/exam-inference-off-main-thread`, commit `5c8f9c6`),
all exam screens now run the model in the background. Retested: no freezes.

**C. A label for an already-closed shadow is ignored (working as designed).**
Step 7 confirmed on live AWS a fix made during code review: a phone that has not yet
heard about a retire can still send labels, and the server no longer counts them or
reopens the trial.

**D. Test leftovers found and cleaned up.**
A local ear test model (`test-shadow`, never in git) was bundled in builds from one
developer machine. Its labels had opened two ear trial rows on dev. Both rows were closed
as retired with a closed marker, the local model was removed, and the two test skin
bundles were deleted from S3.

## 4. State after the test

- `current.json` for every modality unchanged (skin still `2026-12-04`); no shadow running.
- Retrain publishing is in shadow mode: the next approved retrained model starts a trial.
- No email addresses are subscribed to the alert topic yet (`alert_emails` in `dev-retrain`).

## 5. Reproduce

Commands are in `docs/model-shadow-ops.md`. In short:

```bash
scripts/publish-model.sh --slot shadow skin <model-dir> 2026-12-10.2   # start a trial
scripts/publish-model.sh --retire  skin 2026-12-10.2                   # stop it
scripts/publish-model.sh --promote skin 2026-12-10.2                   # or make it current
```
