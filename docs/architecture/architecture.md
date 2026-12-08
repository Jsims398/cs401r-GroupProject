# AI for Life — Target Architecture (v0.3 draft)

![Architecture](architecture.drawio.png)

Source: [`architecture.drawio`](architecture.drawio) (open in draw.io; the PNG also embeds the
editable diagram). Built from [`docs/plan.md`](../plan.md) and the
[shadow model release design](../superpowers/specs/2026-12-01-shadow-model-release-design.md),
plus team decisions from 2026-12-04. Alerts and dashboards are not drawn yet; they are the
next design step.

## Changes since v0.1

- Removed the trial admin Lambda. Only the GitHub workflows called it (to mark trials
  superseded / promoted / retired), and those workflows are not being built.
- Added on-device model monitoring and its AWS storage (top lane).
- The S3 data bucket now has one folder per data category (see below).
- GitHub workflows are a **stretch goal** (grey box): built if time allows, required in a
  production system. (v0.3)

## Flows

**Model monitoring (top lane)**
1. An on-device model monitor in the app records, for both the primary and the shadow model:
   inference latency, errors / crashes, confidence scores, and whether primary and shadow agree.
2. The app uploads metric batches to `POST /telemetry` on the same API Gateway REST API.
3. The Telemetry Lambda validates each batch, writes the raw events to the S3 monitoring
   bucket (`metrics/<modality>/<model-version>/date=YYYY-MM-DD/`), and emits CloudWatch custom
   metrics (namespace `DxAI/OnDevice`) using the embedded metric format.
4. Athena (with a Glue table over the monitoring bucket) is used to compare primary and shadow
   over time. CloudWatch metrics will back the dashboards and alarms decided next.

**Ingest and labeling (middle-top lane)**
1. The app calls API Gateway (REST, stage `v1`, API key + usage plan) over HTTPS.
2. The Ingest / Label Lambda returns a presigned POST; the app uploads the photo or sound
   straight to `data/` in the S3 data bucket.
3. Model results (primary and shadow) and the clinician's review are written to
   `model-results/primary/`, `model-results/shadow/` and `clinician-review/`. The per-exam
   outcome and the trial tally are updated in DynamoDB (`shadow_trials`, `outcomes`) in one
   transaction.
4. When the McNemar rule decides a trial, the Lambda sends `repository_dispatch`
   (`model-promote` / `model-retire`). This starts the GitHub workflows (stretch goal).

**Training and release (middle and bottom lanes)**
1. An ML engineer uploads public datasets to `datasets/` and seeds the baseline models (the
   ONNX files shipped in the app) into `models/baseline/` of the artifacts bucket.
2. A SageMaker Pipeline per modality runs Process → Train → Evaluate → Condition → Register,
   writes ONNX + `_spec.json` to the artifacts bucket, and registers a model package
   (`PendingManualApproval`).
3. An EventBridge rule on Model Package State Change invokes the dispatch Lambda, which sends
   `repository_dispatch: model-shadow`.

**GitHub and app release (right, stretch goal)**
1. `model-update.yml` downloads the artifacts through the OIDC role into
   `assets/models/<m>/shadow/` and opens a Shadow PR; `model-promote.yml` / `model-retire.yml`
   open Promote / Retire PRs.
2. A human merge is the approval. `model-approve.yml` assumes the OIDC role and updates the
   model package (Approved / Rejected, `stage` metadata).
3. A merged PR leads to a new app build; phones run the primary model (shown) and the shadow
   model (hidden) on-device.

If the workflows are not built in time, these steps are done by hand (copy model files into the
app, update the registry status, update the trial row).

## S3 data bucket layout

| Folder | Contents | Written by |
|---|---|---|
| `data/<modality>/<examId>/` | Photo (JPG) or sound (WAV) from the phone + metadata | App, presigned POST |
| `model-results/primary/<modality>/<examId>.json` | Primary (shown) model output | Ingest / Label Lambda |
| `model-results/shadow/<modality>/<examId>.json` | Shadow (hidden) model output | Ingest / Label Lambda |
| `clinician-review/<modality>/<examId>.json` | Clinician label (`confirmed` or `review`), reviewer ID | Ingest / Label Lambda |
| `datasets/` | Public training datasets | ML engineer |
| `processed/` | Pipeline-built training datasets (expire) | SageMaker Pipeline |

The clinician review page on the phone shows the raw data from the phone itself; the review
result is uploaded to `clinician-review/`. Only exams with a clinician review are used for
retraining.

## Services

| Service | Purpose |
|---|---|
| On-device model monitor (app) | Collects latency, errors, confidence and primary-vs-shadow agreement; uploads in batches |
| API Gateway (REST) | `/uploads`, `/uploads/{id}/complete`, `/exams/{id}/label`, `/telemetry`; API key + usage plan |
| Lambda: Telemetry | Validates metric batches, stores events in S3, emits CloudWatch custom metrics |
| Lambda: Ingest / Label | Validation, presigned uploads, model results and reviews, trial tally, McNemar rule |
| Lambda: Model-release dispatch | Turns registry events into `model-shadow` dispatches |
| S3 monitoring bucket | Raw on-device metric events, partitioned by modality, model version, date |
| Athena + Glue | SQL over the monitoring events (primary vs shadow) |
| DynamoDB (on-demand) | `shadow_trials` (per modality + version pair) and `outcomes` (per exam) |
| S3 data bucket (KMS) | Folders above |
| S3 artifacts bucket (KMS) | Baseline and retrained ONNX models + specs |
| SageMaker Pipelines | Per-modality retraining and evaluation against the baseline |
| SageMaker Model Registry | 4 model package groups; approval status and `stage` metadata |
| EventBridge | Model Package State Change → dispatch Lambda |
| IAM OIDC role | GitHub Actions only (stretch goal): read `models/`, `UpdateModelPackage` |
| Secrets Manager | GitHub token for `repository_dispatch` |
| KMS | Customer-managed key for the buckets |
| IAM | MLEngineer (SageMaker execution), DataUploader, Lambda execution roles |
| CloudWatch | Lambda logs + custom metrics (`DxAI/OnDevice`) |
| VPC | Private subnets, S3 gateway endpoint, SageMaker security group; NAT off by default |
| S3 + DynamoDB (state) | Terraform remote state and lock |

## Key design decisions

- Models run on the phone; there is no hosted inference endpoint. A model reaches phones only
  through an app release.
- New models run as a hidden shadow first and are promoted only on clinician-reviewed evidence
  (McNemar test) and a human decision.
- Monitoring metrics hold no photos or sounds, so they live in their own bucket with their own
  retention, apart from the KMS-protected data bucket.
- All health-style data stays in KMS-encrypted, private, TLS-only S3 buckets.

## Built vs planned (2026-12-04)

| Built (LocalStack-verified) | Planned / changes needed |
|---|---|
| VPC, KMS, S3 buckets, IAM, model package groups, EventBridge rule, dispatch Lambda, OIDC role, API Gateway + ingest/label Lambda, DynamoDB tables | SageMaker Pipeline code; telemetry route, Lambda, monitoring bucket, Athena; on-device monitor in the app; data bucket folders renamed from `app-uploads/raw/`, `app-uploads/labeled/`; trial admin Lambda removal; first real `terraform apply`; alerts and dashboards |
