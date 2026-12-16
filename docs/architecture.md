# Design: DxAI data and training on SageMaker

**Status:** proposed, revised 2026-12-07 for the app's shipped models and reviewed cases (see §14) · **Covers:** plan phases 2, 3 and 4 · **Account:** group account, `us-east-2`

How the four DxAI models (heart, lung, ear, skin) in [`ml/dxai/`](../ml/dxai/) get their data into S3
and get retrained, evaluated and registered on SageMaker. It refines [plan.md](plan.md); where the
two disagree, this document reflects what the group account actually allows (checked 2026-12-04).

---

## 1. Goals

1. Every public dataset is in S3 once, unchanged, with a manifest that says exactly which files it holds.
2. Anyone in the group can retrain any modality with one command, and get the same result from the same inputs.
3. A retrained model is only registered if it beats the current **champion** (the newest approved
   model, §6.4) by more than measurement noise, on the same held-out test data. Until something
   better is approved, the champion is the model the app ships today, `baseline-1`, registered once
   (§6.4).
4. Cases that clinicians review in the app (`label.json`, §4.6) become versioned datasets, so every
   model is also measured on real app data, and that data can later be used for training.
5. For any registered model we can answer: which code, which data, which container, which hyperparameters,
   for as long as the model package exists.
6. No data or credentials in git. No health data leaves S3. App uploads are real patient data and
   are only read by jobs inside AWS, never downloaded to a laptop.

**Not in scope:** hosted inference endpoints, the ingest API, app changes (plan phase 5), and the
model-release PR automation (plan phase 4.6). That phase reads the output of this design.

---

## 2. What the account allows (constraints)

These were read from the account, not assumed. They change several choices in plan.md.

| Constraint | Finding | Consequence |
|---|---|---|
| Region | Organization SCP denies most services outside `us-east-2` | Everything runs in `us-east-2` (already applied to Terraform) |
| Training instances | Quota is **0** for `ml.m5.*`, `ml.c5.*` and `ml.g4dn.*`. Quota is **1** for each GPU type in the `g5`, `g6`, `g6e`, `g7`, `g7e` families (on-demand and spot) | Train on **`ml.g6.xlarge`** (smallest GPU type with quota). The plan's `ml.m5.large`/`ml.g4dn.xlarge` cannot run. Only one job per instance type at a time, so the four modalities train one after another |
| Processing instances | Quota only for `ml.t3.medium` (4), `ml.t3.large` (4), `ml.t3.xlarge` (2) | Data preparation and evaluation run on `ml.t3.xlarge` (4 vCPU, 16 GB) |
| Existing resources | Buckets `dxai-raw-…-us-east-2-an` and `dxai-processed-…-us-east-2-an` exist and are **empty** (Q1). A teammate deployed the project infrastructure on 2026-12-04 from a different copy of the Terraform (it has roles this repo lacks: `IngestApi`, `ModelReleaseDispatch`, `GitHubModelRelease`, `TrialAdmin`). Checked 2026-12-07: model package groups `ai-for-life-dev-{heart,lung,ear,skin}` **exist and are empty**; no pipelines, SageMaker models, endpoints or MLflow Apps | Use the existing groups (§7). Sync this repo with the deployed Terraform before any `terraform apply` from here (Q16) |
| App model layout | The app's live models are already in the artifacts bucket: `models/<modality>/<version>/<modality>-<version>.tar.bz2` + `publish.json`, and `models/<modality>/current.json` pointing at the live version. All four are `release_version` `baseline-1` (version `2026-12-04`). The app also runs a **shadow** model beside the live one and records both outputs | This design writes nothing in that layout; the release flow does (§6.6) |
| App uploads | `data` bucket `app-uploads/raw/<modality>/<examId>/`: the image or recording, `metadata.json` (app prediction), `_complete`, and `label.json` once a clinician has reviewed the case (§4.6). 5 cases on 2026-12-07 (2 ear, 3 skin), none reviewed yet | Source for §4.6 |
| Max job runtime | 5 days | Not a limit in practice. We set our own cap (§6) |

Quotas can be raised through Service Quotas if we need CPU training later, but nothing in this design needs it.

---

## 3. Architecture

```text
 Public sources                       Laptop / teammate
 (PhysioNet, Dataverse, …) ─────────► scripts/fetch_public_datasets.py ──► data/<source>/ + _source.json
                                                                           (local staging, gitignored)
                                      S3 data bucket (KMS, versioned)
                                      ─────────────────────────────────
 scripts/upload-datasets.sh  ───────► datasets/<modality>/<source>/...           (raw, never modified)
   (DataUploader role)                datasets/<modality>/<source>/_manifest.json (file list + sha256, written last)

 scripts/stage-pretrained.sh     ───► S3 artifacts bucket: code/pretrained/mobilenet_v3_small-047dcff4.pth

 scripts/register-baseline.py    ───► once per modality: app's baseline-1 bundle → models/baseline/<modality>/
   (developer credentials)            baseline-1/model.tar.gz → model package, status Approved (= champion)

 App (phone) ──► app-uploads/raw/<modality>/<examId>/  {image|audio, metadata.json, _complete}
 Clinician label ───► app-uploads/labeled/<modality>/<examId>/label.json  (truthLabel, truthSource, current + shadow)
 retrain-trigger Lambda (hourly, §15): ≥ 20 new labels → datasets/<modality>/app_feedback/<ts>/ + _manifest.json
                                       → starts pipeline ai-for-life-dev-<modality> with FeedbackSnapshotUri

 python -m ml.pipeline.pipeline run    --modality lung    (upsert at the current commit, then start)
 python -m ml.pipeline.pipeline upsert --modality lung    (define/update only)

 SageMaker Pipeline  ai-for-life-dev-<modality>          (one per modality, same code)
 ┌─────────────────────────────────────────────────────────────────────────────────┐
 │ 1 Prepare      Processing, ml.t3.xlarge                                         │
 │   re-hashes inputs against _manifest.json, checks the data contract (§4.4)      │
 │   reads datasets/…  →  writes processed/<modality>/<exec>/                      │
 │   {train,val,test}.npz (audio) or manifest CSVs (images), splits.json,          │
 │   data_card.json (counts, class balance, input manifest hashes)                 │
 │ 2 Train        Training, ml.g6.xlarge (spot, checkpointed)                      │
 │   ml/training/train_<modality>.py  →  models/<modality>/runs/<exec>/…           │
 │   model.tar.gz {weights.pth, <name>.onnx(.data), <name>_spec.json,              │
 │   MOBILE.md, train_history.json, splits.json, data_card.json}                   │
 │ 3 Evaluate     Processing, ml.t3.xlarge, onnxruntime                            │
 │   finds the champion: newest Approved package (baseline-1 until replaced)       │
 │   scores candidate ONNX *and* champion ONNX on the same test split,             │
 │   and both on the latest app_feedback snapshot ("field test", §6.4)             │
 │   →  models/<modality>/runs/<exec>/evaluation/evaluation.json                   │
 │   (paired bootstrap CI, parity check, spec-contract diff, gate decision)        │
 │   and logs the run to the MLflow App                                            │
 │ 4 Register     Processing, ml.t3.medium, reads evaluation.json:                 │
 │      Quick=true      → succeeds, registers nothing                              │
 │      gate failed     → succeeds, registers nothing, logs gate.reasons           │
 │      gate passed     → model package group ai-for-life-dev-<modality>           │
 │                        status PendingManualApproval, metrics + lineage,         │
 │                        ModelDataUrl = the model.tar.gz from step 2              │
 └─────────────────────────────────────────────────────────────────────────────────┘
          │  execution Failed ──► EventBridge rule → SNS topic → group email (§7)
          ▼  (plan phase 4.6) EventBridge → Lambda → PR in the app repo → merge = Approved
          ▼  release flow (§6.6): Approved package → models/<modality>/<version>/ in the
             app's layout; moving current.json (or the shadow pointer) to it is the promotion
```

The pipeline has no Publish step. The model package's `ModelDataUrl` points at the bundle, and the
release flow turns an **Approved** package into the app's layout (§6.6). Publishing on approval, not
on registration, means it cannot race the 4.6 Lambda, which fires as soon as the package exists.

### Where everything lives, and how long

The rule: **a model package may only point at objects under `models/`**, which has no expiry rule.
Everything under `processed/` and `pipeline/` expires after 30 days and must be rebuildable.

| Location | Written by | Kept | Holds |
|---|---|---|---|
| data `datasets/<modality>/<source>/` | `upload-datasets.sh` | forever, versioned | raw datasets + `_manifest.json` |
| data `app-uploads/raw/<modality>/<examId>/` | the app; `label.json` by the review tool | owned by the app team | one case: input file, `metadata.json`, `_complete`, `label.json` |
| data `datasets/<modality>/app_feedback/<snapshot>/` | retrain-trigger Lambda (§15) | forever, versioned | labelled exams + `labels.csv` + `_manifest.json` (§4.6) |
| artifacts `models/baseline/<modality>/baseline-1/` | `register-baseline.py` (once) | forever | the app's shipped model as `model.tar.gz`, what the baseline-1 package points to |
| artifacts `models/<modality>/<version>/`, `models/<modality>/current.json` | the release flow (§6.6), not this pipeline | forever | bundles the app downloads, and the live pointer |
| data `processed/<modality>/<exec>/` | Prepare | 30 days | spectrogram arrays, image manifests, `splits.json`, `data_card.json` |
| artifacts `code/<git-sha>/`, `code/pretrained/` | `pipeline.py upsert`, `stage-pretrained.sh` | forever | job source code, ImageNet weights |
| artifacts `pipeline/checkpoints/<exec>/` | Train | 30 days | spot checkpoints |
| artifacts `models/<modality>/runs/<exec>/` | Train, Evaluate | until cleaned up (plan 4.5) | `model.tar.gz` (with its own copy of `splits.json` and `data_card.json`), `evaluation/evaluation.json` |
| artifacts `mlflow/` | MLflow App | forever | MLflow artifact store (§6.3) |

Runs that fail the gate are a few MB each. The cleanup script (plan 4.5) deletes `runs/<exec>/`
folders that no model package points to.

### Who owns what

| Layer | Tool | Lives in |
|---|---|---|
| Buckets, KMS key, IAM roles, model package groups, pipeline execution role, failure alerts | Terraform | `infrastructure/` |
| MLflow App (one, shared by all modalities) | created once by `scripts/create-mlflow-app.sh` | ARN in `ml/pipeline/config.py` |
| Pipeline definition (steps, parameters) | SageMaker Python SDK, upserted by a script | `ml/pipeline/pipeline.py` |
| Data preparation, training, evaluation code | Python, shared with local runs | `ml/processing/`, `ml/training/`, `ml/evaluation/`, `ml/dxai/` |
| Data contracts | JSON, reviewed like code | `ml/contracts/<modality>.json` |
| Datasets, processed data, model artifacts | S3 | never git |

This is the usual split: Terraform owns things that must exist before a pipeline can run and that
change rarely. The pipeline definition changes with the ML code, so it is versioned and deployed with
that code.

---

## 4. Data

### 4.1 What goes up

The code references these datasets (`ml/dxai/*.py`):

| Modality | Source folder | S3 prefix (data bucket) | Used by |
|---|---|---|---|
| Heart | `challenge-2016/` (PhysioNet 2016, `training-a…f` + `REFERENCE.csv`) | `datasets/heart/challenge-2016/` | `heart.load_all_spectrograms` |
| Heart | `circor_2022/` (`training_data/`, `training_data.csv`) | `datasets/heart/circor_2022/` | `heart.load_circor_spectrograms` |
| Heart | `yaseen_2018/` (optional, empty today) | `datasets/heart/yaseen_2018/` | `yaseen.load_yaseen_spectrograms` (returns empty if missing) |
| Lung | `icbhi_2017/` (`audio_and_txt_files/`, `patient_diagnosis.csv`) | `datasets/lung/icbhi_2017/` | `lung.parse_icbhi_annotations` |
| Ear | `ear_chile/`, `ear_ocasd/` | `datasets/ear/ear_chile/`, `datasets/ear/ear_ocasd/` | `ear.load_ear_data` |
| Skin | `ham10000/` (images + `HAM10000_metadata.csv`, excluding `hmnist_*.csv`) | `datasets/skin/ham10000/` | `skin.load_skin_data` |

`data/archive/` (listed in plan.md) is **not referenced by any code**, so it is not uploaded unless
someone identifies it (Q3). `*.npz` caches are never uploaded; the Prepare step rebuilds them.

**Where the data comes from.** The datasets are fetched from their official public sources by
`scripts/fetch_public_datasets.py`, not copied from anyone's laptop. It downloads each archive,
unpacks it into `data/<source>/` in the layout the loaders expect, and writes `data/<source>/_source.json`
(origin, archive SHA-256, licence pointer, retrieval time, whether TLS was verified). Status checked
2026-12-04:

| Source | How | Notes |
|---|---|---|
| `challenge-2016`, `circor_2022` | automatic, PhysioNet project zips (1 GB, 450 MB) | One zip each instead of the library's file-by-file `wfdb` download |
| `ham10000` | automatic, Harvard Dataverse | `ml/dxai/skin.py` has the Dataverse file IDs swapped (it would save image zip 1 as the metadata). The script identifies files by their served name; `skin.py` should be fixed in C5 |
| `ear_ocasd` | automatic, GitHub | |
| `ear_chile` | **manual**: figshare serves scripts a browser check | Save the RAR from the figshare link into `data/_downloads/ear_chile/`; the script unpacks it with 7-Zip |
| `icbhi_2017` | automatic with `--allow-expired-cert icbhi_2017`: the official site's TLS certificate has expired | Q10, decided 2026-12-04: downloaded without certificate verification (`tls_verified: false` in the manifest). Checked instead against the published counts: 920 recordings, 126 patients, 6,898 cycles (3,642 normal, 1,864 crackle, 886 wheeze, 506 both), all match |
| `yaseen_2018` | manual, optional (Q6) | Mendeley has no stable download URL |

Because these are fetched fresh, they may not be byte-identical to what `baseline-1` was trained on,
and its split is unknown. So `baseline-1` may have trained on part of our test set (§4.3). That is
one more reason the manifest hash, not the dataset name, identifies the data.

### 4.2 Manifests (dataset versioning)

`scripts/upload-datasets.sh` builds `_manifest.json` for each source (with `ml/datasets/manifest.py`),
syncs the files, checks the object count in S3, and uploads the manifest **last**, so a manifest in
S3 means the upload is complete. It never deletes objects.

```json
{
  "manifest_version": 1,
  "source": "icbhi_2017",
  "modality": "lung",
  "origin": "https://bhichallenge.med.auth.gr/ICBHI_2017_Challenge",
  "license": "see origin page",
  "retrieved_at": "2026-12-05T…Z",
  "tls_verified": true,
  "archives": [{"name": "…zip", "sha256": "…", "bytes": 0, "url": "…"}],
  "uploaded_by": "<iam principal>",
  "uploaded_at": "2026-12-05T…Z",
  "file_count": 1840,
  "total_bytes": 123456789,
  "files_sha256": "<sha256 of the sorted '<path> <sha256>' lines>",
  "hash_rule": "…excluding _manifest.json, _source.json and *.npz, *.part",
  "files": [{"path": "audio_and_txt_files/101_1b1_Al_sc_Meditron.wav", "sha256": "…", "bytes": 0}]
}
```

The per-file list lets Prepare say *which* file changed, not just that something did.

`files_sha256` is the **dataset version**. Prepare copies every input manifest's hash into
`data_card.json`, and Register copies it into the model package metadata, so a model always points
back to the exact data it was trained on. Raw datasets are never edited in place: a corrected
dataset is uploaded under a new source name (e.g. `icbhi_2017_v2/`), and S3 versioning protects
against accidental overwrites.

A manifest is only a claim about the data. Prepare **re-hashes the files it actually read** and fails
if the result differs from `files_sha256`, so a file that was overwritten or deleted after upload
(which versioning allows) cannot slip into a run under the old version number. Hashing ~6 GB on
`ml.t3.xlarge` adds a minute or two.

### 4.3 Splits

The library already makes **group-aware** splits, which matter for honest evaluation:
lung by patient (`patient_stratified_split`), skin by lesion (`skin_lesion_split`), heart by CirCor
patient (`stratified_split(group_ids=…)`), ear stratified by source (`ear_stratified_split`). All use
`seed=42`.

Prepare computes the split **once** and writes `splits.json` (record IDs and group IDs per split).
Train and Evaluate both read that file and never re-split. This guarantees the test set is identical
for the candidate and the champion, and that no patient or lesion is in both train and test. Train
copies `splits.json` and `data_card.json` into `model.tar.gz`, so they last as long as the model does
rather than expiring with `processed/`.

Because the split functions are deterministic (`seed=42`), the same dataset hashes always give the
same split. Evaluate uses this to check the champion: if the champion's `data_card.json` has the same
dataset hashes, the test set was held out for it too. If not, the champion may have trained on part
of our test set, which inflates its score and makes the gate stricter than intended. That is safe,
but we should know, so Evaluate records `champion_test_overlap_possible: true`. This is always the
case for `baseline-1`, which has no `data_card.json`. The field test (§4.6, §6.4) has no such
problem: no model has trained on reviewed app cases yet.

### 4.4 Data contracts and checks

Each modality has a data contract, `ml/contracts/<modality>.json`, in the style of a producer/consumer
contract: the sources it expects, their manifest hashes, and guarantees a consumer can check. Prepare
runs every check before writing anything. **If any check fails, Prepare exits non-zero, the pipeline
stops, and nothing is trained.** The same checks run in CI against the synthetic fixture (§8).

| # | Check | Applies to |
|---|---|---|
| D1 | Re-hashed files match `_manifest.json` (§4.2), and the manifest hash is one the contract lists | all |
| D2 | Every label is in the class list of `ml/reference/specs/<name>_spec.json` | all |
| D3 | Total records and per-class counts within ±2% of the contract's expected counts | all |
| D4 | Every file decodes: audio has an allowed sample rate and is at least the spec's minimum length; images open with Pillow as RGB and meet a minimum size | audio / images |
| D5 | No group ID (patient, lesion) appears in two splits | lung, skin, heart (CirCor) |
| D6 | Every class has at least the contract's minimum count in each of val and test, so per-class metrics (macro-F1, recall) are defined | all |

Expected counts (D3) are filled in from the first full Prepare run, reviewed in a pull request, and
then fixed. Any change to the contract is a reviewed code change. A new dataset version (new source
name, §4.2) needs a contract update before it can be used, which is the point: the data cannot
change without someone noticing. `data_card.json` records the contract version and the result of
each check.

### 4.5 Access

Uploads use the `DataUploader` role (read/write `datasets/`, `app-uploads/{raw,labeled,quarantine}/`,
`models/baseline/` only; checked against the deployed policy 2026-12-07). Pipelines use the
`MLEngineer` role, which cannot overwrite `models/baseline/`, so a pipeline can never replace the
baseline it is compared against. `stage-pretrained.sh` writes `code/` and `register-baseline.py`
creates model packages, which `DataUploader` cannot do, so both run with a developer's own
credentials. The snapshot job (§4.6) runs as `MLEngineer` and needs read access to
`app-uploads/raw/` and write access to `datasets/<modality>/app_feedback/` (§7).

### 4.6 Reviewed app cases (`label.json`)

When a clinician labels an exam in the app, the label route (`services/ingest/labels.py`) writes
`app-uploads/labeled/<modality>/<examId>/label.json`. The exam itself stays in
`app-uploads/raw/<modality>/<examId>/` (input file(s), `metadata.json`, `_complete`):

```json
{
  "examId": "5ee5e7e1-…", "modality": "ear",
  "truthLabel": "COM", "truthSource": "confirmed", "reviewerId": "1111", "labeledAtMs": 1796422020952,
  "modelVersion": "baseline-1",       "current": {"label": "COM", "scores": {"AOM": 5.97e-07, "…": 0}},
  "shadowModelVersion": "test-shadow", "shadow":  {"label": "COM", "scores": {"AOM": 5.97e-07, "…": 0}}
}
```

`modelVersion` and `shadowModelVersion` are the `release_version` field of the model's spec JSON
(`baseline-1` for today's models, the model package version for pipeline models, §6.3). That field ties
a labelled exam back to a model.

Labels (from `services/shadow_trials/labels.py`): heart `normal` / `refer`; lung `normal` / `crackle` /
`wheeze` / `both`; ear and skin the spec classes plus `not_listed`. `truthSource` is `confirmed` (a
diagnosis from follow-up) or `review` (the clinician's blind review); a `review` label can later be
upgraded to `confirmed` in place.

**Snapshot** (`services/retrain/feedback.py`, run by the retrain-trigger Lambda, §15, inside AWS so
patient data never reaches a laptop). It:

1. keeps an exam only if it has `label.json`, `_complete` and an input file, `truthSource` is one of
   `COUNT_SOURCES` (default `confirmed` and `review`, the same weighting as the shadow trials), and
   `truthLabel` is a real class (not `not_listed`). Everything else is counted by reason in `_source.json`;
2. copies every kept exam to `datasets/<modality>/app_feedback/<YYYYMMDDTHHMMSSZ>/<examId>/`, unchanged,
   with its `label.json`;
3. writes `labels.csv` (exam, split, label, source, reviewer, time, input files, the recorded current and
   shadow predictions with their versions), `_source.json`, and `_manifest.json` last, with the same hash
   rule as `upload-datasets.sh` (§4.2; a unit test checks they agree).

Each snapshot is a full, immutable copy of all usable labelled exams at that moment: a new dataset
version like any other source. A relabelled exam shows its new label in the next snapshot; old ones
never change. When a training run is started on a snapshot, `<name>.started.json` is written next to
it; exams in the newest started snapshot no longer count as new.

**Split.** 1 exam in 5, chosen by a hash of the exam ID, is a **field-test** exam and never trained on;
the rest are training data (`split` column). The hash makes the choice the same in every snapshot, so
an exam never moves from test to train. Split by exam, not patient: the app has no patient ID (Q11).

| Part | Use |
|---|---|
| `train` (4 in 5) | Added to the public training data |
| `field_test` (1 in 5) | Evaluate scores the candidate and the champion on it and reports it separately (§6.4). It joins the gate as a guardrail once it has at least Q15's number of exams |

Not the same as the monitoring Celeste needs: promotion and monitoring read `label.json` directly
(live vs shadow agreement with confirmed labels, per model version). The snapshot is for reproducible
training and evaluation. Both read the same files.

---

## 5. Code changes in `ml/`

The library was written for notebooks on one laptop. These are the minimum changes to run it as jobs.
Each is small, and all keep local runs working.

| # | Change | Why |
|---|---|---|
| C1 | `core.py:17`: `PROJECT_ROOT`/`DATA_ROOT`/`MODEL_ROOT` from env vars `DXAI_DATA_ROOT`, `DXAI_CACHE_DIR`, `DXAI_OUTPUT_DIR`, defaulting to `./data` etc. All `*_CACHE_PATH` constants derive from `DXAI_CACHE_DIR` | Hardcoded Windows path. Inside SageMaker, data arrives at `/opt/ml/processing/input/…` or `/opt/ml/input/data/<channel>/` |
| C2 | Set `MPLBACKEND=Agg`; plot helpers take an optional `save_path` and skip `plt.show()` when headless | `plt.show()` in 6 places. Plots become job artifacts instead |
| C3 | `ImageCNN(pretrained=…)` loads weights from `DXAI_PRETRAINED_PATH` when set | Training jobs must not download from the internet (§6.3) |
| C4 | `train_model` accepts batches of `(x, y)` **or** `(x, y, mask)` and passes the mask to the criterion | Heart uses `MaskedBCEWithLogitsLoss` with a 3-tuple loader; the shared loop only handles 2-tuples. The notebook had a separate loop (cell 2) that is not in this repo |
| C5 | Download helpers (`download_*`) are never called from job code; loaders fail fast if data is missing | Data comes only from S3 channels |
| C6 | Split requirements. `ml/requirements.txt` = what the jobs install on top of the container: pinned `onnx`, `onnxruntime`, `scipy`, `wfdb`, `Pillow`, `mlflow`, `sagemaker-mlflow`, and **no `torch`/`torchvision`**. `ml/requirements-local.txt` = `-r requirements.txt` plus `torch`/`torchvision` pinned to the versions in the training container | The prebuilt container installs `requirements.txt` from `source_dir` at start-up. Today's `torch>=2.0` would let pip replace the container's tested PyTorch. Local runs then use the same PyTorch as the jobs |
| C7 | The image manifests (ear, skin) store paths **relative to the `images` channel**, not `s3://` URIs | The training container reads local files under `/opt/ml/input/data/images/`; locally the same relative paths resolve under `DXAI_DATA_ROOT` |

New entry points (plan tasks 3.3–3.5; all four built, 2026-12-09). The job entry scripts sit at the
root of `ml/` because SageMaker runs the entry point from the root of `source_dir`; each is a thin
argparse wrapper around a per-modality module. All run locally with `--quick` (the local data in
`data/icbhi_2017`, or the synthetic fixture of §8 once it exists):

```text
ml/run_prepare.py      → ml/processing/{lung,heart,images}.py   contract checks (checks.py, D1-D6), splits, arrays or image manifest, data_card.json
ml/run_train.py        → ml/training/{lung,heart,images}.py     SM_CHANNEL_DATA (+ image channels) → SM_MODEL_DIR (ONNX, spec, weights, history)
ml/run_evaluate.py     → ml/evaluation/{lung,heart,images}.py   candidate vs champion ONNX → evaluation.json (heart/ear/skin share evaluation/common.py)
ml/run_register.py     → ml/pipeline/register.py       PendingManualApproval package if the gate passed (§6.5)
ml/evaluation/gate.py         the gate rule (§6.5) as one pure, unit-tested function
ml/evaluation/metrics.py      metrics and the paired, patient-wise bootstrap
ml/contracts/<modality>.json  the data contract (§4.4): dataset hashes, classes, expected counts, split
ml/pipeline/pipeline.py       dry-run | run | upsert | start | describe  --modality …  (parameter FeedbackSnapshotUri, §15)
scripts/register-baseline.py  [--dry-run]  one-off: baseline-1 → Approved package (§6.4)
```

Local environment: `python -m venv .venv-ml && .venv-ml/Scripts/pip install -r ml/requirements-local.txt
"sagemaker>=2.250,<3"`. Unit tests: `tests/ml/` (numpy-only parts skip without numpy).

`run` is the normal command: upsert at the current commit, then start. `upsert` uploads `ml/` to
`code/<git-sha>/` and tags the pipeline with that SHA. `start` refuses to run if the working tree is
dirty or the pipeline's `git_sha` tag is not `HEAD`, because the pipeline runs whatever code was last
upserted, not the code on your disk.

Training logic comes from the library functions (`train_image_model`, `train_model`, the
`build_*_loaders`, `export_*`). If someone still has `DxAI.ipynb`, cells 2–11 should be checked
against the scripts so hyperparameters match the shipped models (Q4).

---

## 6. Pipeline steps in detail

> **Built so far (2026-12-09): all four modalities.** `ai-for-life-dev-{lung,heart,ear,skin}` have
> Prepare → Train → Evaluate → Register as described below. Local Quick runs of all four passed against
> their `baseline-1` champions, and full Prepare runs passed every data check (D1–D6) on the real data.
> Per-modality differences:
> - **heart:** PhysioNet 2016 + CirCor 2022. Yaseen 2018 (in baseline-1's training data) is not in S3, so
>   pipeline models train without it. Spectrograms are 157 frames wide (the app's input), not the
>   library's 153: the 10 s signal is zero-padded to 40960 samples (Q19).
> - **ear, skin:** Prepare writes an image manifest (C7); Train gets each dataset folder as a channel
>   next to `data`, plus `pretrained` (`code/pretrained/`, C3); Evaluate mounts the images. The ONNX is
>   saved as `<name>.onnx` + `<name>.onnx.data`, the layout the app ships.
>
> Not built yet, and marked where they appear: checkpoint/resume on spot interruption (an interrupted
> job restarts from epoch 1), MLflow logging,
> and `volume_kms_key` (the MLEngineer role has no `kms:CreateGrant`; outputs do use `output_kms_key`).
> `UseSpot` and `CommitSha` are not parameters: spot is always on, and the commit is fixed per
> upsert (the pipeline's `git_sha` tag, passed to every job as `DXAI_GIT_SHA`).

### 6.1 Parameters (per execution)

| Parameter | Default | Notes |
|---|---|---|
| `TrainInstanceType` | `ml.g6.xlarge` | Any type with quota (§2) |
| `UseSpot` | `true` | Up to ~70% cheaper; requires checkpointing |
| `MaxEpochs` | modality default from the library | Lowered for smoke tests |
| `Quick` | `false` | `true` uses the library's quick mode for a cheap end-to-end check. Quick runs evaluate but **never register** |
| `MinImprovement` | `0.0` | The lower end of the 95% interval on (candidate − champion) must be above this (§6.5) |
| `BootstrapSamples` | `1000` | Resamples for that interval |
| `CommitSha` | set by `run` | Recorded on the execution and the model package |
| `FeedbackSnapshotUri` | `""` | Set by the retrain trigger (§15): an `app_feedback` snapshot whose `train` rows are added to training and whose `field_test` rows Evaluate reports. Empty = public data only |

### 6.2 Prepare (Processing, `ml.t3.xlarge`)

Container: the same PyTorch DLC image as training, CPU variant, so preprocessing code and
dependencies are identical. Inputs: the modality's `datasets/` prefixes and its contract. First it
runs the contract checks (§4.4); a failure stops the pipeline here. Outputs to
`processed/<modality>/<execution-id>/`. Audio modalities write spectrogram arrays (lung is ~1 GB,
which fits in 16 GB RAM); image modalities write CSV manifests of relative image paths and labels
(C7) instead of copying images. `processed/` expires after 30 days by lifecycle rule. It can always
be rebuilt from raw data, the code commit and the manifest hashes, and the parts a model needs to
explain itself (`splits.json`, `data_card.json`) are copied into the model bundle.

### 6.3 Train (Training, `ml.g6.xlarge`)

- **Image:** prebuilt PyTorch training DLC `pytorch-training:2.8.0-gpu-py312` (Prepare, Evaluate and
  Register use the `cpu` variant). 2.8.0 is the newest version the SageMaker SDK v2 resolves; newer DLCs
  exist but would need their image URIs hardcoded. The full image URI is recorded in the model
  package (`training_image`). Local runs may use a newer PyTorch: the ONNX export pins the TorchScript
  exporter (`dynamo=False`) so every version writes the same single-file `.onnx` the app ships.
- **Code:** `ml/` uploaded as `source_dir` to `code/<git-sha>/`. The pipeline refuses to start from
  a dirty working tree, so every run maps to a commit.
- **Channels:** `train`, `val` (from Prepare), plus for ear/skin `images` (the raw `datasets/`
  prefixes the manifests point into) and `pretrained` (ImageNet weights from `code/pretrained/`).
- **Network:** the training *code* needs no internet (C3, C5), and no job call depends on it:
  MLflow logging happens in Evaluate, not here. Start without a VPC config and **without network
  isolation**. The prebuilt container installs `requirements.txt` from PyPI at start-up, and
  isolation blocks that. Isolation is a later hardening step that needs one of: a custom image with
  the dependencies built in (an ECR repository and a build step), or wheels vendored into `source_dir`
  with `--no-index --find-links` in `requirements.txt` (to be tested).
- **Encryption:** every training and processing job sets `volume_kms_key` and `output_kms_key` to
  the project KMS key, so scratch volumes and outputs are encrypted with our key, not the default.
- **Spot and checkpoints:** checkpoints go to `pipeline/checkpoints/<execution-id>/`. The scripts
  resume from the latest checkpoint if one exists. `max_run` 4 h, `max_wait` 8 h.
- **Metrics:** the scripts print `metric: name=value` lines, and pipeline `metric_definitions` turn
  them into CloudWatch metrics (train/val loss, per-epoch validation metrics) while the job runs. The
  same values go into `train_history.json`, which Evaluate logs to the **SageMaker MLflow App**
  together with the hyperparameters, evaluation results, gate decision and lineage tags. The
  serverless MLflow App has no charge (unlike an MLflow tracking server, ~$0.60/hour), so there is
  no cost reason to skip it.
- **Output:** `output_path` is `models/<modality>/runs/<execution-id>/` (never `pipeline/`, which
  expires). `model.tar.gz` holds the weights, ONNX (`.onnx` and `.onnx.data` where the exporter
  produces one), the spec JSON, `MOBILE.md`, loss-curve PNGs, `train_history.json`, and copies of
  `splits.json` and `data_card.json`. The file names match the app's (`ear_cnn.onnx`,
  `ear_cnn_spec.json`, …) so the release flow can copy them as they are.
- **`release_version`:** for a pipeline model it is the **model package version** (the shadow-release
  design, `docs/superpowers/specs/2026-12-01-shadow-model-release-design.md` §5.3). It is only known after
  Register, so Train writes `"release_version": "unreleased"` and whatever ships the model sets it: the
  shadow-PR workflow for the APK copy, the publish Lambda (§15) for the download copy. The app reports it
  as `modelVersion` in `label.json`.
- **Inputs:** the public datasets, plus the `train` rows of the snapshot in the `FeedbackSnapshotUri`
  parameter (§15) when one is given.

### 6.4 Evaluate (Processing, `ml.t3.xlarge`)

Scores the **candidate ONNX** and the **champion ONNX** with `onnxruntime`, on the same test split.
Scoring the ONNX files (not the PyTorch weights) means we evaluate exactly what the app will run.

**The champion** is the package in `ai-for-life-dev-<modality>` with metadata `stage=current`: the
model clinicians see. The shadow-release workflows move `stage` (`shadow` → `current`, old one →
`retired`) and set `Approved` only on promotion. If no package has `stage=current`, the newest Approved
package is used. The ONNX comes from its `ModelDataUrl`.

**The first champion is `baseline-1`, the model the app ships today** (decided 2026-12-07, replacing
the 2026-12-04 "no seeded baselines" decision now that the shipped models are known). Each modality
gets it registered once, by `scripts/register-baseline.py`:

1. download the live bundle named by `models/<modality>/current.json` and check its `sha256`;
2. repackage its files (`.onnx`, `.onnx.data`, `_spec.json`) as `model.tar.gz`, the same layout a
   trained model has, and upload it to `models/baseline/<modality>/baseline-1/`;
3. create a model package in `ai-for-life-dev-<modality>`, status **Approved** (it is already live),
   with `ModelDataUrl` pointing at that file and metadata `release_version=baseline-1`,
   `modality`, `stage=current`, `source=app`, the bundle and model sha256s, and
   `trained_by=unknown-pre-pipeline`. Done for all four on 2026-12-07 (`stage`/`modality` added 2026-12-08).

Evaluate then reads `baseline-1` the same way it reads any other champion, so there is no special
case in the code. It records `champion_test_overlap_possible: true` for it (§4.3).

The app's `ear/shadow` model is a byte-for-byte copy of `ear/current` relabelled `test-shadow` (a test
of the shadow mechanism), so it is not registered.

**Field test.** Evaluate also scores both models on the newest `app_feedback` snapshot for the
modality (§4.6), when one exists, and writes the result to a separate `field_test` block: case count,
the primary metric for each model, and per-class counts. While the snapshot is small this is reported,
not gated (stage A). For the champion it also compares Evaluate's scores with the scores the app
recorded in `label.json` for the same files. A large difference means the app prepares inputs
differently from the training code (training/serving skew), which is worth knowing before any model
is shipped. It is reported as `field_test.skew_max_abs_diff`.

**Noise.** Test sets here are small (hundreds of recordings or images), so a candidate can beat the
champion by chance. Evaluate runs a **paired bootstrap**: it resamples the test set by **group**
(patient for lung and CirCor heart, lesion for skin, recording for PhysioNet heart, image for ear),
`BootstrapSamples` times with a fixed seed, and recomputes the primary metric for both models on
each resample. The 2.5th and 97.5th percentiles of (candidate − champion) give a 95% interval.
Resampling by group matters because recordings from one patient are not independent.

Also checks:

- **Parity:** PyTorch vs ONNX outputs on 32 test samples agree within `1e-4`.
- **Contract:** diff of the candidate spec against `ml/reference/specs/<name>_spec.json` (preprocessing,
  classes, thresholds, input/output shapes). Any difference sets `needs_code_changes=true`, which
  phase 4.6 turns into a PR label (see plan.md "Model release rules").

Writes `evaluation.json` to `models/<modality>/runs/<execution-id>/evaluation/`, in SageMaker's
model-quality format, plus a `comparison` block (both models' metrics, the bootstrap interval, the
champion), a `gate` block (`passed`, and the reason for every check that failed), and
`champion_test_overlap_possible` (§4.3). Then it logs the run to MLflow.

| Modality | Primary metric (gate) | Guardrails (must not drop by more than 0.02 vs champion) |
|---|---|---|
| Heart | Sensitivity of `audible_abnormal` at threshold 0.35 (screening: missing a case is the costly error) | Specificity at 0.35, ROC-AUC of `audible_abnormal` |
| Lung | ICBHI score: the mean of specificity (normal cycles called normal) and sensitivity (abnormal cycles given the right abnormal class). It is the standard benchmark for this dataset | Macro-F1 |
| Ear | Macro-F1 over 5 classes | Accuracy |
| Skin | Macro-F1 over 7 classes (the classes are heavily imbalanced, so accuracy is misleading) | Melanoma (MEL) recall, accuracy |

Thresholds come from the spec, so the gate measures the decision rule the app actually uses.

### 6.5 Gate and Register

- **Gate rule** (in `ml/evaluation/gate.py`, computed by Evaluate). With a champion, a candidate
  passes only if all hold:
  1. the lower end of the 95% bootstrap interval on (candidate − champion) for the primary metric is
     above `MinImprovement`, so the win is bigger than the noise;
  2. no guardrail metric drops by more than 0.02 against the champion;
  3. the ONNX/PyTorch parity check passes.

  **Without a champion** (only possible if `baseline-1` was never registered for that modality, or
  was rejected), it passes only if:
  1. the lower end of the 95% bootstrap interval of **each** primary and guardrail metric is at or
     above its floor in `ml/contracts/<modality>.json` (`first_model_floors`);
  2. the parity check passes.

  The floors are a group decision (Q9), reviewed like any contract change. With `baseline-1`
  registered they are a safety net, not on the normal path. If a modality has no champion and no
  floors, the gate fails with "no champion and no floors" rather than registering anything by
  default. Floors cover the guardrails too because a single metric can be gamed: a heart model that
  flags everyone has perfect sensitivity and zero specificity.

  The Register step (a small Processing job) only reads `gate.passed` and `quick` from
  `evaluation.json`. The rule has **one** implementation, in Python, with unit tests, instead of a
  second copy in the pipeline definition that could drift from it. On a failed gate nothing is
  registered and the step still succeeds, logging `gate.reasons`: a rejection is an expected outcome,
  so it does not mark the execution `Failed` or fire the failure alerts, which stay for real errors.
  The decision and its reasons are in `evaluation.json` and the curated `model_evaluations` table. (Register is a Processing step rather than a `ModelStep` because it also
  copies the app files to `artifacts_uri` and writes metadata values SageMaker accepts.)

  On small test sets (ear especially), the honest answer will often be "not shown to be better", and
  the run fails the gate even when the point estimate went up. That is intended. The point estimates
  are still in `evaluation.json` and MLflow.
- **Register:** model package in `ai-for-life-dev-<modality>`, status `PendingManualApproval`,
  `ModelDataUrl` = the `model.tar.gz` under `models/<modality>/runs/<execution-id>/`, with
  `evaluation.json` attached as model metrics and this metadata:
  - required by the dispatch Lambda (`services/model_release/dispatch.py`): `modality`,
    `artifacts_uri` (`s3://<artifacts>/models/<modality>/runs/<exec>/`), `metrics`;
  - required by the publish Lambda (§15): `source=pipeline`;
  - lineage: `git_sha`, `dataset_hashes`, `feedback_snapshot`, `contract_version`, `image_uri`,
    `hyperparameters`, `spec_version`, `needs_code_changes`, `champion`, `pipeline_execution_arn`,
    `mlflow_run_id`.

  Metadata values may only contain letters, digits, spaces and `_.:/=+-@` (max 256 characters; found
  when registering `baseline-1`). So `metrics` cannot be the JSON string the dispatch Lambda expects
  (Q17); until that is settled it is written as `primary=0.812 guardrail_accuracy=0.90 n_test=412`, which
  the dispatch Lambda logs as "not valid JSON" and sends as empty metrics.

Registering as `PendingManualApproval` starts the human part (§6.6).

### 6.6 Release and promotion (the human part)

From registration on, the flow is the group's shadow-release design
(`docs/superpowers/specs/2026-12-01-shadow-model-release-design.md`), plus the publish Lambda (§15):

| Step | Who / what | Result |
|---|---|---|
| 1 | dispatch Lambda (deployed) on `PendingManualApproval` | `model-shadow` dispatch to the app repo |
| 2 | **a person merges the shadow PR** | the app runs the candidate hidden, next to the live model |
| 3 | label Lambda (deployed) | every clinician label scores both; McNemar test, 50–200 labels |
| 4 | trial decides | `model-promote` or `model-retire` dispatch → PR |
| 5 | **a person merges the promote PR** | workflow sets the package `Approved`, `stage=current` |
| 6 | publish Lambda (§15, deployed 2026-12-08) on `Approved` | `models/<modality>/<version>/` + `current.json`: phones that download models get it |

So a model is checked offline by the gate, then on real patients as a hidden shadow, and reaches
clinicians only after two merges by a person. A person can also approve a package directly in the
SageMaker console; step 6 runs the same way. Rollback: `scripts/publish-model.sh --rollback <modality>
<previous version>` (the alert email names it). Versions follow `publish-model.sh`: `YYYY-MM-DD`, then
`YYYY-MM-DD.2`, … (answers Q13).

---

## 7. Terraform additions

| Module | Adds | Plan task |
|---|---|---|
| `ml_pipeline` (new) | Pipeline execution role (pass `MLEngineer` to jobs, read/write `processed/` and `pipeline/`, read `datasets/`, write `models/<modality>/runs/`); optional EventBridge schedule, disabled. The 4 model package groups `ai-for-life-dev-<modality>` **already exist** (created by the teammate's Terraform): take them over with `import` blocks after the repos are synced (Q16), never by creating new ones | 4.2 |
| `ml_pipeline` (new) | **Failure alerts:** SNS topic `ai-for-life-dev-ml-alerts` with an email subscription per group member, and an EventBridge rule on *SageMaker Model Building Pipeline Execution Status Change* with status `Failed` for the four pipelines. A gate rejection also arrives this way, which is wanted: someone should look at it | 4.2 |
| `storage` call (existing) | Add the `mlflow/` prefix to the artifacts bucket (no expiry) | — |
| `iam` (existing) | `MLEngineer` may write `models/<modality>/runs/` but not `models/baseline/` (the deny already exists). Add: read `app-uploads/raw/*` and write `datasets/*/app_feedback/*` for the snapshot job (§4.6); `kms:CreateGrant` on the project key with `kms:GrantIsForAWSResource=true` (needed for `volume_kms_key`); read/write `mlflow/`; the MLflow App permissions (create/describe the app, presigned URL, and logging runs; check the exact action names against the MLflow App documentation when writing the policy) | — |
| `retrain` (new, deployed 2026-12-08 as `environments/dev-retrain`) | Hourly retrain-trigger Lambda, publish Lambda on `Approved`, SNS topic `ai-for-life-dev-ml-alerts` with pipeline-failure rule (§15). Its own state (`dev-retrain/terraform.tfstate`) because `dev`'s state holds resources from an unmerged branch | 4.7 |
| `sagemaker` (optional) | Studio domain, only if the group wants the Studio UI. Pipelines, the registry and the MLflow App all work without it, and a domain adds cost | 4.1, now optional |

---

## 8. Quality gates and CI

Run on every pull request to this repo (GitHub Actions, no AWS credentials needed):

- `make check` (fmt, validate, names, secrets): already exists.
- `pytest tests/`: unit tests for split determinism and no patient/lesion overlap, the manifest
  hashing, each data-contract check (a passing and a failing case), the evaluation metrics, the
  bootstrap interval, the gate rule (`gate.py`), champion selection (newest Approved package, and
  the no-champion case with and without floors, using a fake SageMaker client), the `start` commit check, and the spec-contract diff.
  The snapshot filter (§4.6): a fixture of fake cases covering unreviewed, not confirmed, unknown
  label, missing `_complete`, and valid; only the valid ones are kept and the rest counted by reason.
- **Synthetic fixture:** `tests/fixtures/make_fixture.py` generates a tiny dataset per modality in the
  same folder layout as the real sources (short noise WAVs, small random JPEGs, CSV labels), with
  enough fake patients and lesions per class for the group-aware splits to work. `sample_data/` has
  only 2–7 files per modality, which is too few to split, so it is used only for a final
  load-and-predict check.
- Smoke test: `prepare → train --quick → evaluate` for each modality on CPU against the fixture.
  This catches broken scripts before they cost GPU time.
- `pipeline.py upsert --dry-run`: builds the pipeline definition JSON without calling AWS.

Pushing pipeline definitions from CI (instead of from a laptop) needs a GitHub OIDC role for this
repo. That fits naturally with the `model_release` module in phase 4.6 and can wait until then.

---

## 9. Cost (estimate, check the SageMaker pricing page)

| Item | Estimate |
|---|---|
| S3, ~6 GB datasets + artifacts | < $0.20 / month |
| KMS key | $1 / month |
| Prepare + Evaluate on `ml.t3.xlarge` | cents per run |
| Train on `ml.g6.xlarge` | roughly $1–1.5 / hour on demand, less on spot. Heart and lung should take well under an hour; skin (10k images) is the longest |
| One full retrain of all four modalities | likely under $10 on demand |
| Studio domain (if created) | only while apps are running; stop them |
| SageMaker MLflow App (serverless) | no charge (an MLflow tracking server would be ~$0.60/hour, ~$438/month) |
| SNS email + EventBridge failure rule | effectively $0 at this volume |
| Kept run folders under `models/<modality>/runs/` | a few MB each; unregistered ones are cleaned up |

Controls: no endpoints; schedule disabled; spot by default; `max_run` caps; `Quick` for any test
run; teardown script (plan task 4.5). Set an AWS Budget alert on the account if the owner agrees (Q5).

---

## 10. Execution order

Each step has a clear "done" so the group can split the work.

| Step | Work | Done when |
|---|---|---|
| 0 | Resolve open questions Q1–Q2. `bootstrap-state.sh`, `terraform apply` in dev | Buckets, KMS key and roles exist in `us-east-2` (plan 1.6) |
| 1 | `fetch_public_datasets.py` (stage locally, can start before step 0); `upload-datasets.sh` with manifests; `stage-pretrained.sh` | Every dataset prefix has `_manifest.json` in S3; ImageNet weights in `code/pretrained/` (plan 2.1). **Done 2026-12-04** |
| 1b | `register-baseline.py` for all four modalities | Each group has one Approved package, `release_version=baseline-1`, whose `model.tar.gz` sha256 matches the live app bundle (plan 2.2) |
| 1c | Retrain trigger + publish Lambdas, alerts (`modules/retrain`, `environments/dev-retrain`) | **Done 2026-12-08**: deployed; hourly check runs; publish Lambda verified on real Approved events (skips baseline-1) |
| 2 | Code changes C1–C7; synthetic fixture | `pytest` passes; all `dxai` modules import with no hardcoded paths (plan 3.2) |
| 3 | `prepare.py` (with contract checks), `train_<modality>.py`, `evaluate.py`, `gate.py` | Local smoke test passes for all four on the fixture (plan 3.3–3.6) |
| 3b | Data contracts | One local `prepare.py` run per modality on the full data fills in expected counts; `ml/contracts/*.json` reviewed and merged |
| 4 | `ml_pipeline` Terraform module (groups, alerts), IAM additions, MLflow App; `pipeline.py` | `upsert --dry-run` produces valid JSON; groups exist; a test message reaches everyone on the SNS topic (plan 4.2, 4.3) |
| 5 | First real run: **lung**, `Quick=true` | Prepare, Train and Evaluate complete; `evaluation.json` is under `models/lung/runs/`; the run is in MLflow; nothing is registered (Quick) |
| 6 | Full lung run, then heart, ear, skin | Each modality has a successful execution and either a registered package or a recorded gate failure (reasons in `evaluation.json`); evidence in `docs/evidence/` (plan 4.4) |
| 7 | Cost summary and teardown script | plan 4.5 |

Lung goes first: it is the smallest dataset, uses the shared training loop as is, and has no
pretrained-weights dependency.

---

## 11. Open questions

| # | Question | Who | Default if no answer |
|---|---|---|---|
| Q1 | The empty `dxai-raw-…` / `dxai-processed-…` buckets: who created them, and can we use the Terraform-managed buckets instead? | Owner (Celeste) | Leave them alone and use Terraform buckets |
| Q2 | Can `AccountFullAccessRole` create IAM roles and SageMaker resources, or does an SCP block that? | First `terraform apply` will show | — |
| Q3 | What is `data/archive/`? | Whoever has the original data | Don't upload |
| Q4 | Is `DxAI.ipynb` (cells 2–11) available, so training hyperparameters and splits can match the shipped models? | Jared | Use library defaults and document them |
| Q5 | Budget limit and alert? | Group | Alert at $25/month |
| Q6 | Is Yaseen 2018 needed for heart? The loader works without it | Group | Train without it |
| Q7 | Can we create a SageMaker MLflow App in `us-east-2` under the organization's SCPs? | First `create-mlflow-app.sh` will show | If blocked: keep CloudWatch metrics + `evaluation.json` only, and log nothing else |
| Q8 | Who gets the failure-alert emails? | Group | Every group member subscribes |
| Q9 | Floors per modality (`first_model_floors`, §6.5). **Lower priority since 2026-12-07:** only used if a modality has no champion | Group | None: the gate fails if a modality has no champion |
| Q10 | ~~ICBHI download with an expired certificate~~ **Decided 2026-12-04:** downloaded without verification, then checked against the published counts (§4.1) | — | — |
| Q11 | Can the app add a patient (or device) ID to `metadata.json`/`label.json`? Without it, two exams of one patient can land in train and test (§4.6 stage B) | App team | Split by `examId` and record the risk in `data_card.json` |
| Q12 | ~~Heart and lung label format~~ **Answered by the code:** heart `normal`/`refer`, lung `normal`/`crackle`/`wheeze`/`both` (§4.6) | — | — |
| Q13 | ~~Who publishes, version names~~ **Answered 2026-12-08:** the publish Lambda on `Approved`, versions as `publish-model.sh` (§6.6, §15) | — | — |
| Q14 | ~~Where `label.json` lives~~ **Answered by the code:** `app-uploads/labeled/<modality>/<examId>/label.json` (§4.6) | — | — |
| Q15 | How many field-test exams per modality before the field test joins the gate (§4.6)? | Group | 50 per modality |
| Q17 | The dispatch Lambda expects `metrics` as a JSON string in `CustomerMetadataProperties`, but SageMaker rejects `{`, `"` and `,` there. Read metrics from the package's `ModelMetrics` (evaluation.json in S3) instead? | Whoever owns `services/model_release` | Flat `key=value` text; PRs show empty metrics |
| Q18 | Retraining waits while a candidate is `PendingManualApproval` (shadow PR, trial or promote PR open), so a trial is never superseded by the next automatic run. A trial needs 50–200 labels, so with 20-label triggers, retraining will often wait for trials. OK? | Group | Yes: one candidate per modality at a time |
| Q19 | The heart model's input is `[1, 2, 64, 157]` (spec and baseline-1's ONNX, whose time axis is fixed at 157), but the training library's STFT of a 10 s, 4 kHz recording gives 153 frames. baseline-1 was most likely trained on 153 and exported with a 157-wide dummy input. How does the app compute 157 frames (centred STFT? padding?) | App team | Pipeline pads the signal to 40960 samples, which gives 157 frames with the library's STFT (§6, heart) |
| Q20 | Yaseen 2018 is in baseline-1's heart training data but not in S3. Upload it (after checking its licence) so pipeline models train on the same sources? | Group | Train without it; recorded in `data_card.json` |
| Q16 | Sync this repo's Terraform with the copy that was deployed (extra roles, model package groups) | Whoever deployed on 2026-12-04 | No `terraform apply` from this repo until done |

---

## 12. Changes after review (2026-12-04)

Compared with the first draft, this version:

1. **Keeps everything a model package points to.** Training and evaluation output go to
   `models/<modality>/runs/<exec>/`, not `pipeline/` (30-day expiry). `splits.json` and
   `data_card.json` are copied into `model.tar.gz`. (§3, §4.3, §6.3)
2. **Compares against the champion, not the original baseline forever.** The champion is the newest
   Approved package. (§6.4; the baseline fallback was later dropped, §13)
3. **Gates on a bootstrap interval instead of a point estimate.** The win must be bigger than the
   noise, and the gate rule has one tested implementation. Quick runs never register. (§6.1, §6.5)
4. **Drops the Publish step.** It raced the phase 4.6 Lambda. 4.6 reads `ModelDataUrl` instead. (§3, §6.5)
5. **Adds data contracts.** Prepare re-hashes its inputs and runs checks D1–D6 before anything
   trains. (§4.2, §4.4)
6. **Leaves network isolation off for now.** The prebuilt container needs PyPI at start-up. Splits
   requirements so jobs never reinstall PyTorch. Sets KMS keys on job volumes and outputs. (§5 C6, §6.3)
7. **Makes `run` the normal command,** and `start` refuses to run code that doesn't match `HEAD`. (§5)
8. **Adds failure alerts** (EventBridge → SNS) and **uses the free MLflow App** for experiment
   tracking, logged from Evaluate so training stays offline. (§6.3, §7)
9. **Uses a synthetic fixture for CI** instead of `sample_data/`, which is too small to split. (§8)
10. **Stores image paths relative to the channel** in the image manifests. (§5 C7)

---

## 13. Changes after the second review (2026-12-04)

1. **No seeded baselines** (reversed 2026-12-07, §14). The models shipped in the app are not uploaded or compared against.
   Every model is trained here from public data. The champion is the newest Approved package; the
   first model of each modality has no champion and must clear group-set floors on every primary
   and guardrail metric (Q9). `seed-baseline-models.sh` and plan task 2.2 are dropped. (§1, §6.4, §6.5)
2. **Datasets come from public sources**, fetched by `scripts/fetch_public_datasets.py` into local
   staging, then uploaded with manifests by `scripts/upload-datasets.sh`. Two sources need a person:
   figshare (ear Chile) blocks scripts, and the ICBHI site's certificate has expired (Q10). (§4.1, §4.2)
3. **The manifest code is shared** (`ml/datasets/manifest.py`) so the upload script and Prepare hash
   data the same way, and the manifest lists every file so a mismatch names the file. (§4.2)
4. **Prefer free services** where the design allows: the MLflow App (not a tracking server), SNS email
   alerts, spot training, no endpoints, no Studio domain.

---

## 14. Changes for the app's models and reviewed cases (2026-12-07)

Found in the account and in the app team's note: the app's `baseline-1` models are already published
in the artifacts bucket, the app runs a shadow model, clinicians' reviews land in `label.json`, and the
four model package groups exist (empty).

1. **`baseline-1` is the first champion.** It is registered once as an Approved package
   (`register-baseline.py`) from the live app bundle, so every new model must beat what the app ships
   today. This reverses §13.1. Floors (Q9) become a safety net. (§1, §6.4, §6.5)
2. **Reviewed app cases become datasets.** A snapshot job inside AWS turns confirmed `label.json`
   cases into immutable, manifested `app_feedback/<date>/` datasets. Used first as a field test,
   later as training data. (§4.6)
3. **Field test and skew check** in Evaluate, reported separately from the gate while small. (§6.4)
4. **`release_version` names the model in `label.json`.** (§6.3; revised in §15: it is the package
   version, as in the shadow-release design)
5. **Release and promotion follow the shadow-release design**, in the layout the app already uses
   (`models/<modality>/<version>/`, `current.json`). (§3, §6.6; the publish step is §15)
6. **The existing model package groups are reused**, not recreated. (§2, §7)

---

## 15. Automatic retraining (2026-12-08)

**Requirement (group):** retrain a model whenever 20 new labelled exams have arrived for it; if the
new model beats the current one, it replaces the model phones download, **after a person approves it**.

```text
clinician labels ─► app-uploads/labeled/<m>/<examId>/label.json            (services/ingest, deployed)
        │
 every hour: retrain-trigger Lambda (services/retrain/trigger.py)
        │  usable labels not in the last started snapshot ≥ 20?
        │  and pipeline ai-for-life-dev-<m> exists, no candidate PendingManualApproval,
        │  no DxAI pipeline running (one GPU job at a time)?
        ▼
 snapshot datasets/<m>/app_feedback/<ts>/ (+ _manifest.json) ─► StartPipelineExecution(FeedbackSnapshotUri)
        ▼
 pipeline: Prepare → Train (public data + snapshot train rows) → Evaluate (vs stage=current; field test)
        → Gate → Register PendingManualApproval                        (§6; NOT BUILT YET)
        ▼
 shadow PR → (person merges) → shadow trial on real exams → promote PR → (person merges) → Approved
        ▼                                                                (§6.6, the group's design)
 model-publish Lambda (services/retrain/publish.py) ─► models/<m>/<version>/ + current.json
        ▼
 alerts: SNS ai-for-life-dev-ml-alerts (retrain started, pipeline failed/stopped, publish done/blocked)
```

**Decisions (assumptions, open to correction):**

| Question | Assumption |
|---|---|
| What is a "data point"? | A labelled exam that has its input file: `truthSource` `confirmed` or `review` (the trials weigh both the same), label not `not_listed` |
| Which data does the retrain use? | All public data plus every usable labelled exam so far (the snapshot is cumulative), except the 1-in-5 field-test exams (§4.6) |
| "Surpasses the previous model" | The existing gate (§6.5): better than the `stage=current` model by more than chance on the held-out public test set, no guardrail drop. The field test is reported until it is big enough (Q15) |
| Where is the human approval? | Two merges (shadow PR, promote PR) in the group's flow; or a person approving in the console. Nothing is published without `Approved` |
| Retrain while a candidate is in review? | No (Q18): wait until it is approved or rejected, so trials finish |
| How often to check | Hourly (free at this volume) |
| Several modalities ready at once | One per hour: the account allows one GPU training job at a time |
| Spec changes | Published automatically only if `classes` / `num_classes` / `heads` / `outputs` match the live model. Otherwise blocked with an email: the app needs a code change first |
| Phones that use the APK copy | The promote PR already moves the files in the app repo; the publish Lambda covers phones that download models (`models/<m>/current.json`, the model-distribution endpoint) |

**Deployed now** (`infrastructure/environments/dev-retrain`, 18 resources, nothing existing changed):

| Resource | State |
|---|---|
| `ai-for-life-dev-retrain-trigger` Lambda + hourly rule | Running. Counts labels every hour; starts nothing until the pipelines exist (`no_pipeline`). First run: ear 2/20, skin 1/20, heart 0, lung 0 |
| `ai-for-life-dev-model-publish` Lambda + `Approved` rule | Running, `PUBLISH_MODE=pointer`. Verified on real events: it skipped the four `baseline-1` packages (`source=app`) and left `current.json` alone |
| `ai-for-life-dev-ml-alerts` SNS topic + pipeline-failure rule | No subscribers yet: add addresses in `terraform.tfvars` (`alert_emails`) and confirm the emails |

**Still to build** before the loop runs end to end: the training pipeline (§5, §6, steps 2–6 of §10),
which must accept the `FeedbackSnapshotUri` parameter and register with the metadata in §6.5; and the
app repo workflows (shadow, promote, approve) from the shadow-release design.

Operating it: [retrain-runbook.md](retrain-runbook.md).


## 16. Feature Store, Glue and Athena (2026-12-09)

**What they are for.** Three questions the platform could not answer without digging through S3 by hand:

1. **Lineage:** which exact samples (with their split, label, patient group and dataset version) did
   model package X train and test on?
2. **Drift:** does the data the app sends look like the data the models were trained on?
3. **Field performance and history:** how often do the live and shadow models agree with clinicians,
   and how have pipeline runs compared with their champions over time?

```text
 Prepare (every pipeline run) ──PutRecord──► Feature Store  ai-for-life-dev-<m>-samples  (offline store only)
     one record per sample                     s3://<data>/feature-store/  ─┐
                                                                            │  Glue Data Catalog
 Glue job ai-for-life-dev-curate (daily 07:00 UTC, Python shell, 1/16 DPU)  ├─► ai_for_life_dev_ml
   app-uploads/labeled/*/label.json + raw/ ─► curated/app_labels/          ─┤     <m>_samples (4)
   models/*/runs/*/evaluation/evaluation.json ─► curated/model_evaluations/ ┘     app_labels, model_evaluations
                                                                                       │
                                               Athena workgroup ai-for-life-dev-ml ◄───┘ saved queries
```

**Feature Store.** One offline-only feature group per modality, `ai-for-life-dev-<m>-samples`. Record
identifier `sample_id`, event time `event_time` (when the Prepare run started); the offline store keeps
every run's records, so `pipeline_execution_id` picks out one run's training set.

| Feature | What |
|---|---|
| `sample_id` | `icbhi_2017/<wav>@<start>-<end>` (one breathing cycle), `challenge-2016/<subset>/<record>`, `circor_2022/<wav>`, `<dataset>/<image path>`, or `app_feedback/<examId>` |
| `source`, `source_version` | dataset and its manifest hash (§4.2), or `app_feedback` and the snapshot name |
| `group_id`, `split`, `label`, `label_index` | the unit splits are made by (patient, lesion, exam), where the sample went, its class |
| `pipeline_execution_id`, `code_version`, `quick` | the run that prepared it |
| audio quality (lung, heart) | `spectral_centroid`, `active_frame_fraction`, `mel_p05`, `mel_p95`, `low_band_mean`, `high_band_mean`, `frame_energy_std`, `delta_abs_mean`, computed on the model's input (log-mel normalized per sample, so absolute loudness is already gone) |
| image quality (ear, skin) | `width`, `height`, `file_bytes`, `mean_red/green/blue`, `brightness_std` (contrast), `sharpness` (variance of the Laplacian) |

- The definitions are in one file, `ml/contracts/features.json`. Prepare
  (`ml/processing/features.py`) builds records from it, and Terraform creates the feature groups from
  it, so the two cannot disagree.
- Changing a feature group's definitions means replacing it: add a new group rather than editing one.
- Prepare also writes `features.csv` next to its other outputs.
- If any record fails to write, the step fails. The store is the lineage record, so a run without it
  should not produce a model.
- Register adds `feature_group` to the model package metadata. A package's samples are that group's
  rows whose `pipeline_execution_id` is the end of its `pipeline_execution_arn`.
- **Why no online store:** nothing serves features at inference time. The phone computes its own input
  from the recording or photo, so an online store would cost money and do nothing.

**Glue.**
- **Database:** `ai_for_life_dev_ml` holds the four offline-store tables, which Feature Store created,
  and two curated tables, which Terraform defines.
- **Curated tables:** both use partition projection on `modality`, so no crawler is needed.
- **Curation job:** `ai-for-life-dev-curate` (`ml/glue/curate.py`) rewrites the curated tables in full on
  each run, because they're small:
  - `app_labels`: one row per `label.json`.
    - Whether a label is usable for training, and if not why (`skip_reason`), comes from the retrain
      trigger's own code (`services/retrain/feedback.parse_label`, loaded from `code/glue/services.zip`).
      The table and the trigger therefore count the same labels.
    - It also records `split` (train or field_test, §4.6), whether the exam upload is complete, and
      whether the live and shadow models matched the clinician.
  - `model_evaluations`: one row per pipeline `evaluation.json`. It holds the primary metric for the
    candidate and the champion, the 95% CI of the difference, the gate result and reasons, the parity
    check, the test overlap flag, and the full metrics as JSON.

**Athena.**
- The workgroup `ai-for-life-dev-ml` enforces KMS-encrypted results in `s3://<artifacts>/athena-results/`
  and a 1 GB scan limit per query. The tables are a few MB.
- Saved queries:

| Query | Answers |
|---|---|
| `<m>-training-set-of-a-run` | samples per split, source, dataset version and label for one execution (lineage) |
| `<m>-app-vs-training-drift` | per quality feature, standardized difference between app samples and the training split in the newest full run. Beyond about ±0.5, check before trusting the model on app data |
| `app-field-accuracy` | live and shadow model accuracy on usable clinician labels, per modality, model version and week |
| `app-label-flow` | labels per modality and week, how many count toward the 20 that start a retrain, why the rest don't |
| `pipeline-evaluation-history` | every evaluation: candidate vs champion, CI, gate, parity |

**Privacy.**
- Patient data stays in the account and under the project key:
  - curated tables in the data bucket (`curated/`)
  - the offline store in the data bucket (`feature-store/`)
  - query results encrypted with the project key
- `app_labels` has no exam metadata (no age, sex or device). It holds the label document's fields and
  counts only.

**Infrastructure.**
- Lives in `infrastructure/modules/data_catalog`, applied as its own stack, `environments/dev-data`
  (26 resources).
- Like `dev-retrain`, it only adds resources. It looks up the buckets, key and MLEngineer role by name.
- MLEngineer gets an inline policy, `feature-store`, with:
  - `PutRecord` on the four groups
  - write access to `feature-store/`
  - Glue table access for the four tables
- The curation job has its own role, `ai-for-life-dev-GlueCurate`. It can read labels and evaluations,
  write `curated/`, and read its code.

**Cost (estimate).**

| Item | Estimate |
|---|---|
| Feature Store writes | about $1.25 per million records. One full run of all four modalities is about 25,000 records, so a few cents |
| Glue job | 1/16 DPU at $0.44 per DPU-hour, about 15 s a day: under $0.05 a month |
| Athena | $5 per TB scanned, over tables of a few MB: effectively free |
| Glue Data Catalog | within the free tier |
