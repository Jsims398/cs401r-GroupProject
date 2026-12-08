# Shadow Model Release — Design

**Date:** 2026-12-01
**Status:** Draft for approval
**Extends:** [plan.md](../../plan.md) Phase 4.6 (automated model-release PRs)
**Repos touched:** `cs401r-GroupProject` (AWS + Lambdas), `Jsims398/cs401r-android-app` (app + workflows)

## 1. Intent

Today's plan: a retrained model that beats the baseline offline opens a PR in the app repo,
and merging it replaces the model for everyone. Offline test scores do not prove a model
is better on real patients and real phone recordings.

This design adds a **shadow trial** between "merged" and "shown to clinicians":

1. A merged model ships to phones as a **shadow**: it runs on every exam, its result is
   saved, and it is **never shown**.
2. Clinicians later add a **label** to saved exams: ideally a **confirmed diagnosis** (follow-up
   visit, specialist), otherwise their own **review** of the recording/photo with model answers
   hidden.
3. AWS pools labels from all phones and scores both models against them.
4. When the shadow wins by enough, AWS opens a **promote PR**. A person merges it and the
   shadow becomes the model clinicians see.

Side benefit: every label is clinician-provided, which the plan already needs
(`app-uploads/labeled/`) and does not have a source for today.

## 2. Goals, non-goals, anti-goals

**Goals**
- New models are judged on real exams against clinician labels before anyone sees their output.
- Every model change on the phone (add shadow, promote, retire) is a reviewed, merged PR.
- Labels become training data for the next run.

**Non-goals (this version)**
- Downloading models to phones without an app release (Approach 2, later).
- Per-user randomized A/B (rejected: patients would get results from an unproven model).
- Users voting between two shown results (rejected: lay users cannot judge correctness;
  bias toward reassuring answers).
- More than one shadow per modality at a time.
- Real per-user authentication (Cognito etc.). See Known risks.

**Anti-goals (failure even if it "works")**
- A shadow result is visible during the exam, or in the label screen before the label is saved.
- A model is promoted without a human merging the promote PR.
- Label or exam data leaves the phone when the user's "share data" setting is off, or lands
  outside the KMS-encrypted data bucket.
- Labels from different model-version pairs are pooled together.
- Someone without the clinician PIN can enter labels.

## 3. Constraints

- Models are app assets; any change reaches phones only through a new app build. Total size of
  all four models is ~10 MB, so shipping a shadow copy of each is acceptable.
- Model settings (preprocessing, classes, thresholds) are hardcoded in Kotlin runners today
  (`EAR_MODEL_SPEC`, `HeartRunner.THRESHOLD_ABNORMAL`, etc.). A shadow with different
  settings cannot run that way.
- The app's ingest client exists (`docs/api/ingest-api.md` in the app repo) but the AWS backend
  for it is not built; plan.md lists it as a later phase. **This design pulls it forward.**
- The app's Room DB has real migrations (`MIGRATION_2_3`); new columns need `MIGRATION_3_4`.
- Upload is gated by the existing `SyncPrefs.isSharingEnabled()` (default **off**).
- Class project: few devices. Trial thresholds must be config so tests/demos can use small values.
- Budget: Lambdas + one DynamoDB table (on-demand) only.

## 4. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| 1 | **Bundle both models in the APK.** PRs add files under `shadow/`, promote PR moves `shadow/` → `current/`. | Reuses Phase 4.6 almost as-is, fewest moving parts, every change is a commit. Each step needs an app rebuild. | **Chosen** |
| 2 | Phone downloads models from S3 using a `models.json` manifest; PRs change only the manifest. | No reinstall, fast promotion. Much more app code (download, cache, hash check, fallback) plus a publish step. | Later; the `current/` + `shadow/` layout keeps this path open. |
| 3 | Run the shadow in the cloud on uploaded exams. | Requires uploading every exam; app is built for on-device inference. | Rejected |

Promotion decision: **AWS pools all phones, opens a promote PR, human merges** (chosen over
each phone switching on its own data — one phone has too few exams, and a person should sign
off on what clinicians see).

## 5. Design

### 5.1 End-to-end flow

```
SageMaker pipeline → Model Registry (PendingManualApproval)
   → EventBridge → dispatch Lambda → repository_dispatch "model-shadow"
   → workflow model-update.yml: files into assets/models/<m>/shadow/, open SHADOW PR
   → human merges → model-approve.yml: package metadata stage=shadow
   → app release: every exam runs current (shown) + shadow (hidden), both saved
   → clinician (PIN) adds label in History: confirmed diagnosis or blind review
   → app POSTs label → label Lambda: writes labeled record to S3, updates DynamoDB tally
   → tally passes rule → repository_dispatch "model-promote"
   → workflow opens PROMOTE PR (shadow/ → current/)
   → human merges → package Approved, stage=current; old current package stage=retired
   → app release: new model is shown
```

### 5.2 App asset layout

```
app/src/main/assets/models/<modality>/
  current/  <name>.onnx  [<name>.onnx.data]  <name>_spec.json
  shadow/   <name>.onnx  [<name>.onnx.data]  <name>_spec.json     (absent when no trial)
```
Migration: move today's files into `current/` in one PR; add `"release_version": "baseline-1"` to their specs.

### 5.3 App changes

**Specs from JSON**
- Runners build `ModelSpec` by reading the `_spec.json` next to the ONNX instead of hardcoded
  constants. Each runner is constructed with a folder (`current` or `shadow`).
- Decision thresholds come from the spec JSON's existing keys: `inference.thresholds`
  (heart, per head) or `inference.threshold` applied to each name in `outputs` (lung).
  The `ml/dxai` export step already writes them.
- New spec key `release_version` = the SageMaker model package version, written by the
  shadow-PR workflow. Today's models use `baseline-1` (no registry package). The existing
  `version` key (training version) is left alone.
- Model files are cached in `filesDir` keyed by install time, so an app update always uses the
  bundled model (today's copy-if-missing cache would keep running a stale model).

**Shadow rule** — a shadow must have the same spec `classes` list as current. The shadow-PR
workflow fails its check otherwise. (Different classes = a product change, not a trial.)

**Exam run**
- Current runs first; its result is shown exactly as today.
- If `shadow/` exists, the shadow runs afterwards on the same captured input, off the UI path.
- A shadow crash or timeout is logged and ignored; it never blocks or changes the shown result.

**Storage (`MIGRATION_3_4`)** — new nullable columns on `exam_results`:
`modelVersion`, `shadowModelVersion`, `shadowLabel`, `shadowProbabilitiesCsv`,
`truthLabel`, `truthSource` (`confirmed` | `review`), `reviewerId`, `labeledAtMs`,
`labelSyncStatus`.

**Clinician mode**
- Settings → "Clinician mode": set a 4–6 digit PIN and a reviewer ID (free text, e.g. initials).
- PIN stored only as a salted hash in app prefs. Unlocks the label screen for 15 minutes.
- No PIN set → label screen unavailable.

**How clinicians get there** (decided 2026-12-01)
- Today past exams are reachable only via Start → Sex → Age → Home ("Recent Tests", last 5) →
  Past Result, which needs a new patient first, lists 5 exams, and shows the model answer.
  None of that suits labeling.
- New **"Review exams"** entry on the Start screen, next to AI Mode and Settings. It asks for
  the clinician PIN, then opens a **Review list**:
  - Filter chips: All / Heart / Lung / Ear / Skin.
  - "Needs label (N)": exams with no label, newest first; each row shows modality, date, sex,
    age range — **never the model's answer**.
  - "Labeled – review only (N)": exams that can still be upgraded with a confirmed diagnosis.
  - Tapping a row opens the label screen.
- **Past Result** gets an "Add label" button only for unlabeled exams; it opens the same blind
  label screen (after the PIN), not a label control beside the shown answer.

```
Start: [New exam] [AI Mode] [Review exams] [Settings]
Review exams (PIN, 15 min) → [All][Heart][Lung][Ear][Skin]
   Needs label (12)            Ear · Nov 28 · F 20-29  ›
   Labeled – review only (5)   Lung · Nov 27 · M 60-69 ›
      ↓
   Label screen (blind) → Save → Reveal both answers (read-only)
```

**Label screen** (from the Review list or Past Result "Add label", PIN required)
1. Shows recording/photo, patient context, exam date. **No model answers.**
2. Clinician chooses the source:
   - **Confirmed diagnosis** (from a follow-up visit / specialist), or
   - **My review** (their own judgment from the recording/photo).
3. Clinician picks the label (options per modality in 5.5), or "Unsure" (nothing saved).
4. After save, both models' answers are revealed (interest only).
5. A `review` label can later be replaced by a `confirmed` one. A `confirmed` label is final
   (correction = contact admin; out of scope).

**Label upload** — new call, same API key + HTTPS + sharing-setting rules as ingest:
`POST {BASE}exams/{examId}/label`
```json
{ "modality": "ear", "truthLabel": "AOM", "truthSource": "review",
  "reviewerId": "jd", "labeledAtMs": 1796047509000,
  "modelVersion": "baseline-1", "current": { "label": "AOM", "scores": { "AOM": 0.81 } },
  "shadowModelVersion": "3", "shadow": { "label": "COM", "scores": { "COM": 0.62 } } }
```
(synthetic values). Exams without a shadow result are still uploaded: they are training labels.

### 5.4 AWS changes (`cs401r-GroupProject`)

- **Ingest API backend** (pulled forward from Phase 5): API Gateway + API key + Lambdas for the
  full existing contract (`uploads`, presigned POST, `complete`) plus the new `label` route.
- **Label Lambda**
  - Validates: modality, `truthLabel` in the modality's allowed list, `truthSource` value,
    non-empty `reviewerId`. 400 otherwise.
  - Writes `app-uploads/labeled/<modality>/<examId>/label.json`.
  - Stores a per-exam outcome item in DynamoDB (`examId` → current right?, shadow right?,
    source, reviewer). If an exam is relabeled (`review` → `confirmed`), the old outcome is
    removed from the tally and the new one added, in one transaction.
  - Updates trial row `shadow_trials`, key = (`modality`, `currentVersion#shadowVersion`):
    `n`, `both_right`, `only_current_right`, `only_shadow_right`, `both_wrong`,
    `n_confirmed`, `status`.
  - Evaluates the rule (5.5). On a decision: conditional write `status=decided`, then one
    `repository_dispatch` (`model-promote` or `model-retire`). Fires once.
- **GitHub token** stays in Secrets Manager (plan.md 4.6.3). OIDC role (4.6.2) also gets
  `sagemaker:UpdateModelPackage` for stage metadata.
- **Registry state:** `CustomerMetadataProperties.stage` = `shadow` | `current` | `retired`;
  `ModelApprovalStatus` = Approved only when promoted, Rejected when retired.

### 5.5 Scoring and promotion rule

**Label options and "correct" per modality**

| Modality | Clinician picks | Model is correct when |
|---|---|---|
| heart | `normal` / `refer` | model's shown decision matches (refer = abnormal ≥ threshold_abnormal OR diastolic ≥ threshold_diastolic) |
| lung | `normal` / `crackle` / `wheeze` / `both` | model's class (from crackle/wheeze ≥ threshold) matches |
| ear | spec classes + `not_listed` | top-1 class matches; `not_listed` = both wrong |
| skin | spec classes + `not_listed` | top-1 class matches; `not_listed` = both wrong |

"Unsure" is never saved, so it never counts.

**Rule** (per trial row, after each label):
- `status=open` and `n ≥ N_MIN` (default 50).
- **Promote** if `only_shadow_right > only_current_right` and McNemar's exact test on those two
  counts gives p < `P_MAX` (default 0.05).
- **Retire** if `n ≥ N_MAX` (default 200) and promote not met.
- `confirmed` and `review` labels count equally. The promote/retire PR body splits every count
  by source and by reviewer, so the human merging can see if one reviewer or review-only labels
  drove the result.
- `N_MIN`, `N_MAX`, `P_MAX` are Terraform variables. Dev/test use small values (e.g. 6 / 10).

**Trial states:** `open` → `decided` (PR open; labels still stored, not counted) →
`promoted` | `retired`. `superseded` when a newer shadow is merged for that modality.

### 5.6 GitHub workflows (app repo)

| Workflow | Trigger | Does |
|---|---|---|
| `model-update.yml` (4.6.5, changed) | `repository_dispatch: model-shadow` | OIDC → download → write to `shadow/`, set spec `release_version` → check classes match → PR "Shadow: <m> v<x>" with offline metrics. Fails if a promote/retire PR for that modality is open. |
| `model-promote.yml` (new) | `repository_dispatch: model-promote` | PR "Promote: <m> v<x>" moving `shadow/` → `current/`, body = trial table (n, four counts, p-value, split by source and reviewer) |
| `model-retire.yml` (new) | `repository_dispatch: model-retire` | PR removing `shadow/`, same table |
| `model-approve.yml` (4.6.6, changed) | PR merged/closed, by label | shadow merged → stage=shadow, old trial row superseded. Promote merged → Approved + stage=current, old current → retired, row=promoted. Retire merged → Rejected, row=retired. Promote closed unmerged → Rejected + dispatch `model-retire`. Shadow PR closed unmerged → Rejected. |

Rollback: revert the promote PR and release the app.

### 5.7 Prerequisites and order

1. plan.md 1.6 (first real dev apply) and Phase 4.6 (model PR pipeline).
2. Ingest API backend (full contract).
3. App: specs-from-JSON + `current/` move (no behavior change; ship alone).
4. App: shadow run + storage migration.
5. App: clinician mode + label screen + label upload. AWS: label Lambda + trial table.
6. Promote/retire workflows; E2E dry run.

### 5.8 Testing

- App: spec JSON loading matches today's hardcoded values; shadow failure isolation (shadow
  throws → shown result unchanged); `MIGRATION_3_4`; PIN gate; model answers hidden until
  label saved; relabel review → confirmed; label upload respects sharing setting.
- AWS: label Lambda with moto (validation, tally math, relabel adjust, fire-once dispatch,
  decided/superseded states); McNemar against known values; Terraform validate + LocalStack.
- E2E dry run with small thresholds: lung shadow PR → fake labels → promote PR opens.
  Screenshot to `docs/evidence/`.

## 6. Decisions (by the user)

- Shadow mode, not per-user A/B and not user voting.
- Clinician labels are the source of truth.
- Promotion: AWS pools all phones, opens a promote PR, human merges.
- Delivery: Approach 1 (both models bundled in the app).
- Reviewers: clinician PIN unlocks labeling; each label records a reviewer ID.
- Labels: confirmed diagnosis preferred; blind review (answers hidden) as fallback.

## 7. My calls (open to correction)

- Label locked after reveal, except review → confirmed upgrade.
- Same-classes rule for shadows.
- Defaults N_MIN 50, P_MAX 0.05, N_MAX 200; small values in dev.
- Per-modality label options and "correct" rules in 5.5 (heart scored on the shown refer/normal).
- Confirmed and review labels weigh equally; PR shows the split.
- PIN as salted hash in prefs, 15-minute unlock; reviewer ID is free text.
- Registry stage stored in `CustomerMetadataProperties`; baseline version `baseline-1`.
- While a decision PR is open: trial stops counting, new shadow PRs blocked.

## 8. Known risks

- **Shared API key.** The PIN is enforced in the app only. Anyone with the API key could post
  forged labels directly. Acceptable for the class project; real per-reviewer auth (e.g.
  Cognito) is the fix later. The reviewer split in the PR body is the human check meanwhile.
- **Anchoring in review labels.** The clinician saw the current model's answer during the exam,
  which can bias a `review` label toward current (making the shadow's job harder, not easier).
  `confirmed` labels avoid this; the PR body shows how many labels were confirmed.
- **Small sample.** Few devices may never reach N_MIN in production thresholds.

## 9. Left to the builder

- Exact label screen layout and History entry point.
- Lambda packaging, DynamoDB item shapes beyond fields listed.
- How the `ml/dxai` export step writes thresholds into the spec JSON.
- Task breakdown and how this merges into plan.md's phase list.

## 10. Revision 2026-12-08 (user decisions)

- GitHub PR/workflow path dropped; release is AWS only.
- Shadow model is delivered OTA via `models/<m>/shadow.json`.
- ML engineer runs `publish_shadow` / `promote` / `retire` on the `model_admin` Lambda from the console or CLI (SageMaker approval buttons maybe later).
- Trial decision emails go out via SNS instead of `repository_dispatch`.
- A daily digest email is sent.
- Promotion stays manual.
- Sections 5.1 delivery, 5.6 and the `model_release` dispatch are superseded.
