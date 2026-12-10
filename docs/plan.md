# AI for Life — Infrastructure & ML Platform Plan

Mock company **AI for Life** hosts the data and model-training platform behind the
DxAI screening app (heart / lung / ear / skin). This repo provisions AWS infrastructure
with Terraform (mirroring the `cs401r-jsims1` structure) and retrains the four DxAI
models on SageMaker, publishing them as ONNX for the Android app.

## Scope decisions

| Decision | Choice |
|---|---|
| Modalities | Heart, Lung, Ear, Skin only (no `dxai_2` models) |
| Data ingest | **Manual upload to S3 for now** (script). REST API is a later phase. |
| Model output | ONNX artifacts in S3 (no hosted endpoint) |
| Training | SageMaker Training Jobs (prebuilt PyTorch container), orchestrated by SageMaker Pipelines |
| Environments | `local` (LocalStack) and `dev` (real AWS) |
| Region | **us-east-2** for `dev`: the group account's organization SCP denies most services elsewhere (`local` stays us-east-1; LocalStack ignores region) |
| App repo | Group copy of `quinnsnell/DxAI-Android`: **`Jsims398/cs401r-android-app`** (local: `C:\Users\Jared\Documents\Repos\ML-Devops\GroupProject\cs401r-android-app`). Receives model-update PRs now; API client later. |
| Model release | Improved model → **automated PR** to the app fork; human merge = approval |

## Architecture (current phase)

```
Public datasets (local disk) ──┐
App exports (ZIP: metadata.json + WAV/JPG) ──┤  scripts/upload-*.sh  (manual)
                                              ▼
              S3 data bucket  (KMS, private, versioned)
                datasets/  app-uploads/raw/  app-uploads/labeled/  processed/
                                              │
          manual trigger / optional EventBridge schedule
                                              ▼
   SageMaker Pipeline (per modality)
     Processing  → build spectrogram / image datasets  (datasets/ + labeled/)
     Training    → PyTorch estimator, ml/training/train_<modality>.py
     Evaluate    → evaluation.json (sens/spec, accuracy, macro-F1)
     Condition   → beats baseline?
     Register    → SageMaker Model Registry (model package group per modality)
                                              ▼
              S3 artifacts bucket
                models/baseline/<modality>/   models/<modality>/<version>/{.onnx,.onnx.data,_spec.json}
                                              │
   Model Registry: new package = PendingManualApproval
                                              ▼
   EventBridge rule (SageMaker Model Package State Change)
                                              ▼
   Lambda → GitHub repository_dispatch → app fork
                                              ▼
   GitHub Actions (app fork) — assumes AWS role via OIDC (read-only, models/ prefix)
     download ONNX + spec → branch model/<modality>-v<version>
     diff spec vs current → label "weights-only" or "needs-code-changes"
     open PR with metrics table (new vs baseline)
                                              ▼
   Human review → merge = approve (workflow marks package Approved) · close = reject
```

**Model release rules**
- Merge does not update phones — the app must be rebuilt.
- If `_spec.json` preprocessing/classes/thresholds differ from the current asset, the PR is
  labeled `needs-code-changes` and must not merge until the Kotlin runners / `MelSpectrogram.kt`
  are updated (they hardcode those constants). Follows the existing `MODEL_UPDATE.md` process.
- Model files are small (0.4–4.5 MB); committed directly, no Git LFS.

**Future phase (API):** Android app → API Gateway → Lambda (presigned S3 PUT URLs) →
`app-uploads/raw/`, metadata in DynamoDB. Not built now; the S3 prefixes are designed so
the API can drop in without restructuring.

> **Labeling caveat:** app exports carry the *model's prediction* as `label`, not ground truth.
> Only data with a clinician-confirmed label (moved to `app-uploads/labeled/`) is used for
> retraining. Raw app data is never fed back into training directly.

## Repo layout

```
cs401r-GroupProject/
├── README.md  Makefile  docker-compose.yml  .gitignore
├── infrastructure/
│   ├── modules/                 # each: main.tf variables.tf outputs.tf — no hardcoded names
│   │   ├── vpc/                 # ported; NAT off by default
│   │   ├── kms/                 # CMK for buckets
│   │   ├── storage/             # data bucket + artifacts bucket, prefixes via for_each, lifecycle
│   │   ├── iam/                 # SageMakerExecution, MLEngineer, DataUploader roles
│   │   ├── sagemaker/           # domain + user profile (ported)
│   │   ├── ml_pipeline/         # model package groups x4, pipeline role, optional EventBridge rule
│   │   └── model_release/       # GitHub OIDC provider + role, EventBridge rule, dispatch Lambda
│   └── environments/
│       ├── dev/                 # main variables outputs versions backend.tf.example terraform.tfvars.example
│       └── local/               # LocalStack: s3, iam, sts, kms
├── ml/
│   ├── dxai/                    # copied library (paths → env vars)
│   ├── training/                # train_heart.py train_lung.py train_ear.py train_skin.py
│   ├── processing/              # build_dataset.py
│   ├── evaluation/              # evaluate.py
│   ├── pipeline/                # pipeline.py (define / upsert / start)
│   ├── reference/               # HANDOFF.md, docs/mobile/*.md, *_spec.json
│   └── requirements.txt
├── scripts/
│   ├── bootstrap-state.sh       # create tfstate bucket + lock table
│   ├── check-secrets.sh
│   ├── upload-datasets.sh       # data/ → s3://<data>/datasets/
│   ├── upload-app-export.sh     # app ZIP → s3://<data>/app-uploads/raw/<modality>/<examId>/
│   └── seed-baseline-models.sh  # cs401r-android-app/app/src/main/assets/models/* → s3://<artifacts>/models/baseline/
├── sample_data/                 # few WAV/JPG + metadata.json for tests
├── tests/                       # ml/ smoke tests, script tests
└── docs/                        # plan.md, architecture.md, data-handling.md, evidence/
```

Conventions carried over from `cs401r-jsims1`:
- Names built as `"${var.project}-${var.environment}-<thing>"`; `project = "ai-for-life"`.
- Every variable/output has `description` + `type`; feature flags are bools used with `count`.
- Provider in `versions.tf` with `default_tags` (Project, Environment, ManagedBy).
- S3 remote state + DynamoDB lock, created by `bootstrap-state.sh`; only `*.example` backend/tfvars committed.
- Quality gates: `terraform fmt -check -recursive`, `terraform validate`, no `"ai-for-life-dev"` literals in `modules/`.
- **Do not copy `cs401r-jsims1/infrastructure/environments/dev/backend.tf`** — it contains a real account ID.

## Implementation tasks

### Phase 0 — Repo bootstrap
- [x] 0.1 `.gitignore` (tfvars, tfstate, generated backend.tf, .terraform/, venv/, data/, *.npz, *.onnx*, .localstack/), `.gitattributes` (LF for sh/tf/py/Makefile), README, folder layout
- [x] 0.2 Port `scripts/bootstrap-state.sh` (ai-for-life names) and `scripts/check-secrets.sh` (+ GitHub token and committed `backend.tf` checks; tested pass/fail)
- [x] 0.3 `docker-compose.yml` (LocalStack: s3, iam, sts, kms, ec2) + Makefile targets `fmt`, `fmt-check`, `validate`, `check-names`, `check-secrets`, `check`, `local-validate`, `local-destroy`, `local-clean`
- [x] 0.4 Install local tools: Terraform 1.16.6, Docker Desktop, GNU Make 4.4.1, awslocal (2026-11-05). AWS CLI is v1.44 (pip) — v2 recommended, v1 works for our scripts.

### Phase 1 — Core infrastructure
- [x] 1.1 Port `vpc` module (NAT off by default; private route table always exists; free S3 gateway endpoint)
- [x] 1.2 New `kms` module (CMK + alias, yearly rotation, 7-day deletion window; access granted via IAM)
- [x] 1.3 Generic `storage` module called twice (data + artifacts): KMS SSE + bucket key, versioning, public access block, TLS-only bucket policy, prefix `for_each`, lifecycle (expire `processed/`, `pipeline/`, `quarantine/`; old versions; aborted multipart)
- [x] 1.4 `iam` module → **MLEngineer** (SageMaker execution role; SageMakerExecution merged into it) + **DataUploader**; scoped to real bucket/key ARNs; explicit Deny on MLEngineer overwriting `models/baseline/`
- [x] 1.5 `environments/local` + `environments/dev` (+ `backend.tf.example`, `terraform.tfvars.example`). fmt-check ✅ validate ✅ check-names ✅ `make local-validate` ✅ (36 resources; evidence in `docs/evidence/localstack-output.txt`)
- [ ] 1.6 **USER STEP** — first real `terraform apply` in dev (see `docs/model-release-runbook.md`) (needs `bootstrap-state.sh` + AWS credentials) — costs ≈ $1/month (KMS key) while empty

### Phase 2 — Manual data upload
- [ ] 2.1 Datasets from public sources (see [architecture.md](architecture.md) §4.1–4.2)
  - [x] 2.1a `scripts/fetch_public_datasets.py` — download + unpack into `data/<source>/` with `_source.json` (2026-12-04)
  - [x] 2.1b `ml/datasets/manifest.py` + `scripts/upload-datasets.sh` (manifest written last, never deletes) + `scripts/stage-pretrained.sh`
  - [x] 2.1c Stage all sources locally (2026-12-04: all 6 required sources; Yaseen optional and not fetched)
  - [x] 2.1d Upload to S3 — all 6 sources, manifests verified (2026-12-04)
- [x] 2.2 `scripts/register-baseline.py` — done 2026-12-07: `ai-for-life-dev-{heart,lung,ear,skin}` version 1, Approved. Registers the app's live `baseline-1` model per modality as an Approved package (the first champion; architecture.md §6.4, §14). Replaces the dropped `seed-baseline-models.sh`
- [x] 2.3 Labelled-exam snapshots: `services/retrain/feedback.py`, run by the retrain trigger (4.7) → `datasets/<modality>/app_feedback/<ts>/` (architecture.md §4.6)
- [ ] 2.4 `scripts/upload-app-export.sh` — unzip app export, validate `metadata.json`, upload to `app-uploads/raw/<modality>/<examId>/`
- [ ] 2.5 `docs/data-handling.md` — PHI-like handling rules, labeling workflow (`raw/` → `labeled/`)

### Phase 3 — Port ML code
- [x] 3.1 Copy files per the list below into `ml/` and `sample_data/` (done 2026-11-05; provenance in `ml/SOURCES.md`; all `dxai` modules import OK)
- [x] 3.2 (all four: `DXAI_*` env vars in `core.py`, `cache_path=None` in `load_lung_spectrograms`) Replace hardcoded paths (`core.py:17` `PROJECT_ROOT`, cache paths, export paths) with env vars: `SM_CHANNEL_<NAME>`, `SM_MODEL_DIR`, `SM_OUTPUT_DATA_DIR`, falling back to local defaults
- [x] 3.3 (`ml/training/{lung,heart,images}.py` + `ml/run_train.py`; heart's masked loss via `train_model` 3-tuples, C4) Extract `train_<modality>.py` from `DxAI.ipynb` cells 2–11 (argparse hyperparams; heart needs the masked-BCE loop from cell 2)
- [x] 3.4 (`ml/evaluation/{lung,heart,images,common}.py` + `ml/run_evaluate.py`; metrics per architecture.md §6.4, paired group bootstrap vs the registry champion) `evaluate.py` → `evaluation.json` (heart: sensitivity/specificity @0.35; lung: 4-class confusion; ear/skin: accuracy, macro-F1)
- [x] 3.5 (all four; ear/skin re-saved as `.onnx` + `.onnx.data` like the shipped models; legacy exporter pinned with `dynamo=False` so newer PyTorch still writes one self-contained `.onnx`) Export step writes `.onnx`, `.onnx.data`, `_spec.json` matching `HANDOFF.md` contract
- [x] 3.6 (2026-12-09, all four: Quick prepare → train → evaluate on `data/` against each `ai-for-life-dev-<m>/1`; full Prepare passes D1–D6 for heart, ear, skin) Local smoke run of each script on `sample_data/` with QUICK mode

### Phase 4 — SageMaker training
- [ ] 4.1 (Optional, see architecture.md §7) Port `sagemaker` module (domain + user profile)
- [x] 4.2 (module only; schedule + pipeline role come with 4.3) New `ml_pipeline` module: 4 model package groups, pipeline execution role, EventBridge schedule (disabled by default)
- [x] 4.3 (all four built 2026-12-09; Quick runs of all four succeeded on AWS 2026-12-09, on on-demand GPUs because spot had no capacity: `run --on-demand`) `ml/pipeline/pipeline.py`: Prepare (Processing) → Train (ml.g6.xlarge, spot; the account has no CPU training quota, see [architecture.md](architecture.md) §2) → Evaluate (Processing) → Register (Processing: PendingManualApproval if the gate passed, else the step fails with the reasons; publishing happens on approval, architecture.md §6.6)
- [ ] 4.4 First real run on **lung** (cheapest), then heart, ear, skin; save evidence to `docs/evidence/`
- [ ] 4.5 Cost estimate + teardown script
- [ ] 4.7 Automatic retraining (architecture.md §15, [retrain-runbook.md](retrain-runbook.md))
- [x] 4.8 (2026-12-09) Feature Store + Glue + Athena (architecture.md §16, `environments/dev-data`, 26 resources): offline feature groups `ai-for-life-dev-<m>-samples` written by Prepare (lineage + quality features, definitions in `ml/contracts/features.json`); Glue job `ai-for-life-dev-curate` → `app_labels`, `model_evaluations`; Glue database `ai_for_life_dev_ml`; Athena workgroup `ai-for-life-dev-ml` with saved lineage, drift, field-accuracy, label-flow and evaluation-history queries
  - [x] 4.7.1 Trigger Lambda: hourly, ≥ 20 new labels per modality → snapshot → start pipeline; waits while a candidate is in review or a pipeline runs (2026-12-08, deployed)
  - [x] 4.7.2 Publish Lambda: `Approved` pipeline package → `models/<modality>/<version>/` + `current.json` (2026-12-08, deployed, verified on real events)
  - [x] 4.7.3 SNS alerts topic + pipeline-failure rule (2026-12-08, deployed; subscribers still to add)
  - [x] 4.7.4 (all four) Pipeline accepts `FeedbackSnapshotUri` and registers with `source=pipeline`, `modality`, `artifacts_uri` (part of 4.3)
  - [ ] 4.7.5 Move `environments/dev-retrain` into `dev` once the model-distribution branch is merged

### Phase 4.6 — Automated model-release PRs
- [x] 4.6.1 Group app repo created: `Jsims398/cs401r-android-app`
- [ ] 4.6.1b Enable GitHub Actions in app repo; add repo URL to this repo's README
- [x] 4.6.2 `model_release` module (LocalStack-verified): `aws_iam_openid_connect_provider` (token.actions.githubusercontent.com), role trusted only for `repo:Jsims398/cs401r-android-app:*` (repo name passed as a variable, not hardcoded in the module), read-only on `models/` + `sagemaker:UpdateModelPackage` (approve)
- [x] 4.6.3 Dispatch Lambda (`services/model_release/dispatch.py`; reads modality/artifacts_uri/metrics from the package's CustomerMetadataProperties, sends `model-shadow`): on Model Package State Change → `PendingManualApproval`, call GitHub `repository_dispatch` with modality, version, S3 URI, metrics. GitHub token (fine-grained, fork-only, `contents:write` + `pull-requests:write`) stored in Secrets Manager — never in tfvars
- [x] 4.6.4 EventBridge rule → dispatch Lambda (filtered to the 4 model package groups)
- [ ] 4.6.5 Workflow in app fork `.github/workflows/model-update.yml`: OIDC → download artifacts → place in `app/src/main/assets/models/<modality>/` → spec diff → open PR with metrics table + label
- [ ] 4.6.6 Workflow `model-approve.yml`: on PR merge → mark model package `Approved`; on close-unmerged → `Rejected`
- [x] 4.6.7 (dispatch part; spec-diff script moves to P5) Unit tests for dispatch Lambda (moto + mocked GitHub API) and spec-diff script
- [ ] 4.6.8 End-to-end dry run with a lung model; save PR screenshot to `docs/evidence/`

### Phase 5 — Later (not now)
- [x] Ingest REST API (API Gateway + Lambda presigned URLs + DynamoDB) — built and LocalStack-verified in P3 (`docs/superpowers/plans/2026-12-01-p3-ingest-label-api.md`), plus the clinician label route (`docs/api/label-api.md`); real deploy is a user step
- [ ] Android app changes **in the group fork**: HTTP client, Room migrations, sex/ageRange/examId/syncStatus columns, WorkManager upload, consent screen
- [ ] Optional SageMaker serverless inference endpoint

## Files to copy from DxAI

Source repo: `C:\Users\Jared\Documents\Obsidian Vault\DxAI\DxAI` (and siblings).

### Into git (`ml/`)

| Source | Destination | Notes |
|---|---|---|
| `DxAI/dxai/__init__.py`, `core.py`, `image_base.py`, `heart.py`, `lung.py`, `ear.py`, `skin.py`, `yaseen.py`, `mobile_doc.py` | `ml/dxai/` | Core library. Fix `core.py:17` `PROJECT_ROOT`. |
| `DxAI/requirements.txt` | `ml/requirements.txt` | Add `onnx`; pin versions. |
| `DxAI/docs/mobile/{heart,lung,ear,skin}_notes.md` | `ml/reference/mobile/` | Used by `write_mobile_doc`. |
| `DxAI/HANDOFF.md` | `ml/reference/HANDOFF.md` | ONNX/spec contract with the app. |
| `cs401r-android-app/app/src/main/assets/models/*/*_spec.json` | `ml/reference/specs/` | Small; documents I/O shapes. Taken from the app (models in production). |
| `DxAI_models/validate_pipeline.py` | `ml/evaluation/validate_pipeline.py` | Post-train sanity check. |
| `cs401r-android-app/app/src/main/assets/test/{ear,heart,lung,skin}/` (a few files) | `sample_data/` | Fixtures for tests. |
| `DxAI.ipynb` cells 2–11 (logic only) | `ml/training/train_*.py` | Rewritten as scripts; do **not** copy the notebook. |

### Into S3 (not git)

| Source | S3 destination | Size |
|---|---|---|
| `data/challenge-2016`, `circor_2022`, `icbhi_2017`, `archive` | `datasets/heart|lung/...` | ~3 GB |
| `data/ham10000` (excl. `hmnist_*.csv`) | `datasets/skin/ham10000/` | ~2.7 GB |
| `data/ear_chile`, `ear_ocasd` | `datasets/ear/...` | ~29 MB |
| `cs401r-android-app/app/src/main/assets/models/{ear,heart,lung,skin}/` (`.onnx`, `.onnx.data`, `_spec.json`) | `models/baseline/<modality>/` | ~11 MB |

**Baseline = the models shipped in the Android app**, since those are the ones in use.
Retrained models must beat these to be registered. Notes:
- Heart `heart_sound_cnn.onnx` (May 14) has weights embedded; its `.onnx.data` (Apr 29) is an
  unreferenced leftover — seed only `.onnx` + `_spec.json` for heart.
- Lung, ear, skin `.onnx` files reference their `.onnx.data` — both files are required.
- Only ONNX exists in the app (no `.pth`), so baselines are used for **evaluation comparison**,
  not as fine-tuning starting weights. Training starts from ImageNet (ear/skin) or scratch (heart/lung).

### Skip

| Item | Reason |
|---|---|
| Notebook outputs (`DxAI.ipynb`, `train_rppg.ipynb`) | May contain personal recordings / face video |
| `DigitalStethoscope.ipynb`, `pitch/`, `venv/`, `.venv/` | Legacy / marketing / env |
| `dxai_2/` (all) | Out of scope (4 modalities only) |
| `*.npz` caches | Rebuilt by Processing step |
| `heart_sound_cache.npz` (v1), `hmnist_*.csv` | Unused |

## Known issues to resolve
- ~~Heart ONNX sidecar stale~~ → resolved: heart `.onnx` embeds weights; `.data` unused.
- Evaluate step must score the baseline ONNX with `onnxruntime` on the same test split (add `onnxruntime` to requirements).
- `data/yaseen_2018/` is empty → confirm whether heart training requires it.
- App DB uses `fallbackToDestructiveMigration()` → must add real migrations before any sync work (Phase 5).
- AWS budget not decided → keep instances small, EventBridge schedule disabled, document teardown.
