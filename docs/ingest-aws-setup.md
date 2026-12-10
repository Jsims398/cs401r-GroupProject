# Ingest API — how the app reaches AWS, and what it takes to run it

Status: **deployed to real AWS** (2026-12-04, account `313859888070`, region **us-east-2**).
Owner of the AWS side: this repo (`cs401r-GroupProject`).
Owner of the client side: `cs401r-android-app`.

> ### ⚠️ This AWS account only works in us-east-2
>
> The organization SCP `p-sb1sypvp` is **region-scoped**: S3 `CreateBucket`, Lambda,
> DynamoDB, SageMaker, EC2 `CreateVpc` and API Gateway API keys are all denied with
> *"explicit deny in a service control policy"* in us-east-1 and every other region
> tested (us-west-2, eu-west-1), and all succeed in **us-east-2**. The failure looks like
> a broken Terraform config, not a policy. `scripts/bootstrap-state.sh` now rewrites the
> backend region to match `AWS_DEFAULT_REGION`, and `terraform.tfvars` pins
> `aws_region = "us-east-2"`.

This document answers three questions:

1. How does the Android app actually talk to the server? (as-built, from the app source)
2. What already exists in Terraform for it, and what is missing to stand it up in a real account?
3. What should be added to make raw-upload-to-S3 a *retraining-grade* pipeline
   (best practice, not just "it stores bytes")?

The wire contract is normative in
[`cs401r-android-app/docs/api/ingest-api.md`](../../cs401r-android-app/docs/api/ingest-api.md).
This doc does not restate it as authority; it explains the implementation behind it.

---

## 1. How the app reaches the server

### 1.1 The short version

The phone **never proxies exam data through the API**. It makes two small JSON calls to
API Gateway and pushes the actual WAV/JPG files **directly to S3** using a presigned POST
that the Lambda mints. That keeps the Lambda out of the data path — no 25 MB payloads
against Lambda's 6 MB synchronous limit — and keeps S3 credentials off the device.

```mermaid
sequenceDiagram
    autonumber
    participant Phone
    participant WM as WorkManager
    participant API as API Gateway + Lambda
    participant S3

    Note over Phone: Exam saved, sharing ON<br/>syncStatus = PENDING
    Phone->>WM: enqueueNow
    WM->>Phone: ExamSyncWorker runs, network available

    loop each pending exam, up to 50
        Phone->>API: 1. POST /v1/uploads with x-api-key
        API->>S3: write metadata.json
        API-->>Phone: 200 with one presigned POST per file
        Phone->>S3: 2. POST file multipart, no api key
        S3-->>Phone: 204
        Phone->>API: 3. POST /v1/uploads/examId/complete
        API->>S3: write _complete marker
        API-->>Phone: 200
        Note over Phone: mark exam UPLOADED
    end
```

The app gets **no AWS credentials at all**. The only secret on the device is a shared
API key, used solely as a gate on the two API calls (see §1.6 for why that is a
rate-limit, not authentication).

```mermaid
stateDiagram-v2
    [*] --> NOT_SHARED: sharing off, or sample exam
    [*] --> PENDING: sharing on
    PENDING --> UPLOADED: all three calls succeed
    PENDING --> PENDING: retryable error, stays queued
    PENDING --> FAILED: 400 or 413, this exam given up
    UPLOADED --> [*]
    FAILED --> [*]
    NOT_SHARED --> [*]
```

Which call failed decides the outcome, so a `403` is not a `403`:

- **`401`/`403` on ① or ③, or `3xx`/`404`/`405` on ① or ③** → the whole batch stops and
  rows stay `PENDING`. A bad key or a wrong URL must not burn through 50 rows.
- **`400`/`413`** → that one exam becomes `FAILED`, the batch continues.
- **IO/timeout/`429`/`5xx`** → stays `PENDING` and is retried later; a retryable error
  never marks an exam `FAILED`.

#### What the bucket looks like afterwards

```
s3://<project>-<env>-data-<account>/
└── app-uploads/
    ├── raw/
    │   └── heart/
    │       └── 3f2a9c1e-7b4d-4e8a-9c2f-1a2b3c4d5e6f/
    │           ├── metadata.json                  ← written by Lambda at step 1
    │           ├── heart_1796047509000_raw.wav    ← uploaded by the phone at step 2
    │           └── _complete                      ← written by Lambda at step 3
    ├── labeled/                                   ← POST /exams/examId/label
    └── quarantine/                                ← provisioned, currently unused (§4.3)
```

#### Proposed continuation — **not built yet** (§4.3)

Nothing consumes `_complete` today, so a half-uploaded exam is indistinguishable from a
good one in `raw/`.

```mermaid
flowchart LR
    A["S3 ObjectCreated, suffix _complete"] --> B[SQS]
    B --> C[finalize Lambda]
    C -->|all checks pass| D["manifest.json + _validated"]
    C -->|file missing or mismatched| E["quarantine/ + _rejected"]
    B -.->|5 failed attempts| F["DLQ + alarm"]
```

### 1.2 Where the code lives

| Concern | File |
|---|---|
| Transport, JSON, presigned POST replay | `app/src/main/java/com/dxai/app/sync/OkHttpIngestClient.kt` |
| Interfaces + error taxonomy | `app/src/main/java/com/dxai/app/sync/IngestClient.kt` |
| Fallible-upload orchestration, retry decisions | `app/src/main/java/com/dxai/app/sync/ExamUploader.kt` |
| WorkManager entry point | `app/src/main/java/com/dxai/app/sync/ExamSyncWorker.kt` |
| Immediate + nightly scheduling | `app/src/main/java/com/dxai/app/sync/SyncScheduler.kt` |
| URL/key validation and storage | `.../sync/SyncConfig.kt`, `.../sync/SyncPrefs.kt` |
| Queueing decision on exam save | `.../sync/ExamRecorder.kt` |
| Metadata JSON shape | `app/src/main/java/com/dxai/app/util/ExamMetadata.kt` |
| Settings UI | `app/src/main/java/com/dxai/app/ui/DataSharingViewModel.kt` |
| Wire contract (normative) | `cs401r-android-app/docs/api/ingest-api.md` |

### 1.3 Step by step, exactly what goes over the wire

**Enqueue.** When an exam finishes, `ExamRecorder.record()` decides whether it is
shareable:

```kotlin
val shouldShare = prefs.isSharingEnabled() && !isSample
val stored = entity.copy(
    syncStatus = if (shouldShare) SyncStatus.PENDING else SyncStatus.NOT_SHARED,
)
dao.insert(stored)
if (shouldShare) trigger.enqueueNow()
```

`isSample` is true for the bundled `assets/test/**` fixtures, so demo data is never
uploaded. Sharing is **off by default** (`SyncPrefs.KEY_SHARE` defaults to `false`).
A `SyncConfig.isConfigured` check additionally requires an `https://` URL and a
non-placeholder host (`tempwebsite.com` is rejected), so an unconfigured phone parks
rows as `PENDING` instead of hammering a bad URL.

**Attempt.** `ExamSyncWorker` → `ExamUploader.syncPending()` takes a mutex, then reads up
to `BATCH_LIMIT = 50` rows with `syncStatus = PENDING`.

**Call 1 — announce.** `POST {BASE}uploads` with header `x-api-key`, body:

```json
{"examId":"3f2a…","metadata":{ …ExamMetadata.toJson()… },
 "files":[{"name":"heart_1796047509000_raw.wav","contentType":"audio/wav","sizeBytes":123456}]}
```

Files that are missing or zero-length are filtered out client-side before the request,
so `files: []` is a legitimate request (the API answers `uploads: []`).

`ExamMetadata.toJson()` builds the `metadata` object: `examId`, `modality`, `sex`,
`ageRange`, `label`, `confidence`, `timestampMs`, `timestamp` (UTC ISO-8601),
`scores` (named classes from `ScoreLabels`, not positional), `appVersion`,
`disclaimer`. Note `label`/`confidence` are **on-device model output, not ground truth**
— relevant for §4.

The Lambda validates (`services/ingest/validation.py`: ≤10 files, 1..26 214 400 bytes,
`examId` `^[A-Za-z0-9-]{8,64}$`, file names `^[A-Za-z0-9._-]{1,128}$`, no `..`,
modality ∈ heart|lung|ear|skin), writes `metadata.json` itself, then mints one presigned
POST per file with `Conditions=[["content-length-range", 1, 26214400]]` and
`ExpiresIn=300`.

**Call 2 — the bytes.** For each file, `OkHttpIngestClient.uploadFile()` builds a
`multipart/form-data` body with **every** `fields` entry first and the `file` part last.
It POSTs to `target.url`. The `x-api-key` header is deliberately **not** attached here
— an S3 presigned POST rejects unexpected `x-amz-*` headers, and leaking the key to S3
would be pointless exposure. On success S3 answers `204`.

The returned URL is the **regional virtual-hosted endpoint**
(`https://<bucket>.s3.<region>.amazonaws.com/`), because the Lambda builds its S3 client
with an explicit `endpoint_url` and `addressing_style: virtual`. This matters: the client
is created with `followRedirects(false)` and `followSslRedirects(false)`, so a legacy
global-endpoint 307 would surface as a permanent failure. Do not "simplify" that client
config.

**Call 3 — complete.** `POST {BASE}uploads/{examId}/complete` with `{}`. The Lambda HEADs
`app-uploads/raw/<modality>/<examId>/metadata.json` across the four modalities and writes
an empty `_complete` marker. 404 means no upload was ever created for that id.

**Bookkeeping.** Only after all three succeed does `ExamUploader` call
`dao.markUploaded(row.id)`.

### 1.4 Error taxonomy and retry semantics

`IngestException.Kind` is the narrow waist between HTTP and Room state:

| Kind | HTTP triggers | Effect |
|---|---|---|
| `RETRYABLE` | IO/timeout, 408, 429, ≥500, 3xx on the S3 call, 401/403 on the S3 call (expired policy), malformed `uploads` response | Row stays `PENDING`, attempt count recorded, batch continues, worker returns `Result.retry()` |
| `AUTH` | 401/403 on an API call | **Whole batch stops.** No rows marked failed — prevents burning through 50 rows against a bad key |
| `CONFIG` | 3xx / 404 / 405 on an API call, unparseable base URL | Same as `AUTH`: stop the batch, leave rows pending |
| `PERMANENT` | 400, 413, 3xx on S3 | Row → `FAILED`, batch continues |

Two details worth preserving:

- A retryable failure **never** sets `FAILED`. It calls
  `dao.recordFailure(row.id, SyncStatus.PENDING, msg)`, so the row is retried forever
  with an attempt counter for visibility rather than being silently dropped.
- Only exception **class names** are persisted (`e.javaClass.simpleName`), never messages,
  because messages can embed file paths or URLs.

The uploader re-checks `canSend()` between rows, so if the user flips sharing off or clears
the key mid-batch it stops cleanly with `SyncResult(uploaded, retryLater=false)`.

### 1.5 Scheduling

- `enqueueNow()` — `OneTimeWorkRequest`, `ExistingWorkPolicy.REPLACE`, network connected,
  exponential backoff from 30 s. Named `exam-sync-now`.
- `ensureNightly()` — `PeriodicWorkRequest` every 24 h with a 4 h flex window, initial
  delay until the next local 02:00, constraints: network connected **and charging**.
  Named `exam-sync-nightly`.

WorkManager owns the retry loop, so the app survives Doze and process death without a
foreground service.

### 1.6 Configuration and its security posture

`SyncPrefs` stores two strings in the `dxai_sync` SharedPreferences file:
`ingest_base_url` and `ingest_api_key`, plus the `share_results` flag. The API key was
explicitly kept out of saved instance state (commit `a9ddb6c`), and `SyncConfig.toString()`
masks it as `apiKey=***`.

**Honest limitation:** any key shipped to or entered on a phone is extractable. The API key
is a *usage-plan identity*, i.e. a throttle/abuse gate and a way to attribute traffic. It is
not user authentication and it must not be treated as one. See §4.1.

---

## 2. What already exists in Terraform

Nothing about the upload path needs to be written from scratch. The module inventory:

| Module | Path | Role for ingest |
|---|---|---|
| `storage` | `infrastructure/modules/storage` | The private, versioned, SSE-KMS data bucket; creates `app-uploads/{raw,labeled,quarantine}/` prefixes; TLS-only bucket policy; lifecycle for noncurrent versions + aborted multipart |
| `kms` | `infrastructure/modules/kms` | CMK used for bucket default encryption and DynamoDB SSE |
| `ingest_api` | `infrastructure/modules/ingest_api` | The whole API: 3 Lambdas, 2 DynamoDB tables, REST API, routes, deployment/stage, API key, usage plan, IAM. Also serves model distribution: `POST /v1/models/{modality}/latest` ([handoff](model-distribution-handoff.md)) |
| `iam` | `infrastructure/modules/iam` | Human/ML roles (not used by the ingest path) |
| `model_release` | `infrastructure/modules/model_release` | Earlier-phase GitHub token secret + OIDC role; the label route no longer uses it (decisions go out as an SNS alert), but its dispatch Lambda is still deployed and still fires on every `PendingManualApproval` package until a follow-up removes it |

### 2.1 `ingest_api` resource-by-resource

**DynamoDB**

- `<prefix>-label-outcomes` — PK `examId`, GSI `pair-index`. One row per labelled exam.
- `<prefix>-shadow-trials` — PK `modality`, SK `pair` (`"<current>#<shadow>"`). Counter
  row per model version pair, with a `status` state machine (`open` → `decided` →
  `promoted|retired`, any → `superseded`) and a conditional update as the race guard so
  exactly one alert fires.
- Both `PAY_PER_REQUEST`, SSE with the project CMK, PITR on in dev (`enable_pitr`).

**Lambdas** (both Python 3.12, code = one zip of `services/` built by
`data.archive_file` at plan time; `source_code_hash` forces redeploy on code change)

| Function | Handler | Timeout | Env |
|---|---|---|---|
| `<prefix>-ingest` | `ingest.handler.handler` | 25 s | `DATA_BUCKET`, `OUTCOMES_TABLE`, `TRIALS_TABLE`, `N_MIN`, `N_MAX`, `P_MAX`, `ALERT_TOPIC_ARN`, `MODEL_ADMIN_FUNCTION`, `S3_ENDPOINT_URL` |
| `<prefix>-trial-admin` | `shadow_trials.admin.handler` | 15 s | `TRIALS_TABLE` |

The 25 s timeout is deliberate: under the 29 s API Gateway integration limit, with the
comment that stale decisions are re-sent on the next label anyway.

**IAM for the ingest Lambda** — this is the policy that actually defines the security
boundary, so read it rather than trusting a summary:

- `s3:PutObject` on `app-uploads/raw/*` and `app-uploads/labeled/*` only
- `s3:ListBucket` on the bucket **with** `Condition: s3:prefix = app-uploads/raw/*`, and
  `s3:GetObject` on `app-uploads/raw/*`. The comment explains why: without `ListBucket`,
  S3 answers HEAD on a missing key with **403 instead of 404**, which would turn the
  `/complete` probe into a permanent failure instead of a proper 404.
- `kms:GenerateDataKey`, `kms:Encrypt`, `kms:Decrypt` on the project CMK
- DynamoDB item actions on both tables + the GSI
- `sns:Publish` on the alerts topic only (no secrets access, no Lambda invoke)
- Logs scoped to its own log group

**API Gateway**

- REST API, `REGIONAL` endpoint (no CloudFront in front)
- Resources `/uploads`, `/uploads/{examId}/complete`, `/exams/{examId}/label`
- All `POST`, `authorization = "NONE"`, `api_key_required = true`, `AWS_PROXY` integration
- Deployment with a `sha1(jsonencode(...))` trigger over resources/methods/integrations so
  route changes actually redeploy; `create_before_destroy`
- Stage `v1`
- API key `<prefix>-app` + usage plan `<prefix>-app` with `rate_limit` / `burst_limit`
  from variables (default 5/s, burst 10)

**Outputs** the deployer needs: `api_invoke_url` (ends in `/`), `api_key_value`
(sensitive), `rest_api_id`, table names, function names.

### 2.2 Lambda code map

| File | Responsibility |
|---|---|
| `services/ingest/handler.py` | API Gateway proxy entry. Routes on `event["resource"]`, parses JSON, maps exceptions → `400/404/409/413/503/500`. Module-level `_deps` cache keeps the boto3 client warm across invocations. Generic `except` logs the stack but returns `{"error":"internal error"}` so nothing leaks. |
| `services/ingest/validation.py` | All boundary validation; messages are written to be safe to return to the client. Also owns `validate_exam_id`, used to build S3 keys, so traversal is rejected before it can matter. |
| `services/ingest/uploads.py` | `create_upload` (write `metadata.json`, mint presigned POSTs) and `complete_upload` (find modality, write `_complete`). |
| `services/ingest/labels.py` | `POST /exams/{examId}/label`: always writes `app-uploads/labeled/<m>/<examId>/label.json`, then scores the shadow trial and, when it decides, emails the engineer via SNS. `reopen()` on alert failure so a row is never stuck `decided`. |
| `services/ingest/errors.py` | HTTP-mapped exception types. |
| `services/shadow_trials/*` | Pure scoring (McNemar exact), store (transactions, conditional updates), admin actions. |

### 2.3 What is *not* built

Confirmed by reading the modules: there is **no** API Gateway access logging, execution
logging, or method-level throttling; **no** WAF; **no** usage-plan quota; **no** S3 event
notification; **no** CloudWatch alarms; **no** reserved concurrency. `app-uploads/quarantine/`
is created but nothing writes to it. All of this is §4.

Also: `infrastructure/environments/dev/` **is now deployed** (84 resources, 2026-12-04,
us-east-2). Verified live: missing `x-api-key` → 403; `POST /uploads` → 200 with regional
virtual-hosted presigned POSTs; file POST → 204; `/complete` → 200; objects in
`app-uploads/raw/<modality>/<examId>/` with SSE-KMS, versioning and public access blocked.

---

## 3. Implementation checklist (to actually stand it up)

### 3.1 Prerequisites

- Terraform ≥ 1.5, AWS CLI v2, credentials allowed to create S3/DynamoDB/Lambda/IAM/KMS/
  API Gateway/Secrets Manager.
- `make check` green locally (`make venv` first for the pytest deps).
- The alerts topic `<project>-<environment>-ml-alerts` comes from `environments/dev-retrain`,
  so apply that first. The ingest Lambda reads its ARN as `ALERT_TOPIC_ARN` and is told the
  model-admin function name as `MODEL_ADMIN_FUNCTION`, which it prints in the decision email.
  Subscribe the engineer's address(es) to the topic and confirm the subscription email.

### 3.2 Deploy

```bash
# once
bash scripts/bootstrap-state.sh            # state bucket + lock table, writes backend.tf

cd infrastructure/environments/dev
cp terraform.tfvars.example terraform.tfvars
terraform init
# apply environments/dev-retrain FIRST (creates the ml-alerts SNS topic that dev looks up)
terraform plan                             # ~66 resources: vpc, kms, 2 buckets, iam,
                                           # ml_pipeline, model_release, ingest_api
terraform apply
```

The plan will also create the SageMaker/model-release pieces from earlier phases. That is
expected; the label route no longer reads the GitHub token secret.

### 3.3 Subscribe to the trial alert (replaces the GitHub token)

When a shadow trial reaches a decision, the label route publishes one email to the SNS topic
`<project>-<environment>-ml-alerts` (created by `environments/dev-retrain`; the ingest Lambda
gets it as `ALERT_TOPIC_ARN`). The email carries the counts, the p-value and the exact
`aws lambda invoke` command for `MODEL_ADMIN_FUNCTION`. Nothing is promoted or retired
automatically. Add recipients with `alert_emails` in the dev-retrain tfvars, then confirm each
subscription email. No GitHub token or dispatch is involved; see
[model-shadow-ops.md](model-shadow-ops.md) for what to do with the email.

### 3.4 Wire the phone

```bash
terraform output -raw api_invoke_url     # e.g. https://abc123.execute-api.us-east-1.amazonaws.com/v1/
terraform output -raw api_key_value      # treat as a secret
```

In the app: Settings → Data sharing → enable, paste URL and key. The URL must end in `/v1/`
(the app appends `uploads` directly), must be `https://`, and must not contain
`tempwebsite.com` (`SyncConfig.isPlaceholderHost`).

### 3.5 Verify before trusting it

```bash
BASE=$(terraform output -raw api_invoke_url)
KEY=$(terraform output -raw api_key_value)

# 1. key enforced
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "${BASE}uploads" -d '{}'          # expect 403

# 2. happy path
curl -sS -X POST "${BASE}uploads" -H "x-api-key: $KEY" \
  -H 'Content-Type: application/json' \
  -d '{"examId":"smoke-0001-aaaa","metadata":{"modality":"heart"},"files":[]}'

# 3. object landed, encrypted, and a TLS-only bucket
aws s3api head-object --bucket "$(terraform output -raw data_bucket_name)" \
  --key 'app-uploads/raw/heart/smoke-0001-aaaa/metadata.json'
```

Then on a real phone: run one non-sample exam with sharing on, and confirm
`aws s3 ls --recursive s3://<data-bucket>/app-uploads/raw/` shows the files plus
`metadata.json` and `_complete`. Watch `/aws/lambda/ai-for-life-dev-ingest` for the
JSON log line `{"action":"label"|"upload", "examId":..., "outcome":...}`.

### 3.6 Defaults you should decide before a real trial

| Variable | Default | Note |
|---|---|---|
| `trial_n_min` | 50 | Labels before a promote/retire decision is allowed |
| `trial_n_max` | 200 | Labels after which a non-winner is retired |
| `trial_p_max` | 0.05 | McNemar threshold |
| `throttle_rate_limit` / `burst_limit` | 5 / 10 | Class-project sized. A 50-exam backlog at 5 rps is fine; a demo day with 30 phones is not |

---

## 4. Gaps and recommended additions (best practice)

Ordered by "will bite you" rather than by cost.

### 4.1 The API key is not authentication

A shared key that every install carries is extractable from the APK or from a proxy. Today
that means anyone who finds it can upload arbitrary objects into `app-uploads/raw/`
(subject to the 10-file / 25 MB limits and the size/name validation).

Minimum viable hardening, cheapest first:

1. **WAF rate-based rule** on the stage (see 4.2) — bounds the damage of a leaked key.
2. **Usage plan quota** (`quota_settings { limit = 2000, period = "DAY" }`) — caps spend.
3. **Request validation at the edge** (`aws_api_gateway_request_validator` +
   `aws_api_gateway_model`) to reject malformed bodies before Lambda runs. Optional;
   the Lambda already validates, so this only saves invocations.
4. If the project ever leaves the classroom: **Cognito Identity + SigV4**, or a Lambda
   authorizer verifying **Play Integrity** so only genuine app builds from your signing key
   can obtain upload URLs. Both are a bigger change than they look; document the decision
   rather than half-implementing it.

### 4.2 Observability — currently a blind spot

Without these you cannot answer "did uploads stop?" or "why are phones retrying?".

```hcl
# modules/ingest_api/main.tf

resource "aws_cloudwatch_log_group" "api_access" {
  name              = "/aws/apigateway/${local.prefix}-ingest"
  retention_in_days = var.log_retention_days
}

resource "aws_api_gateway_account" "this" {
  cloudwatch_role_arn = aws_iam_role.apigw_cloudwatch.arn
}

resource "aws_api_gateway_method_settings" "all" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  stage_name  = aws_api_gateway_stage.v1.stage_name
  method_path = "*/*"

  settings {
    logging_level          = "INFO"
    data_trace_enabled     = false   # never true: bodies carry health data
    metrics_enabled        = true
    throttling_rate_limit  = var.throttle_rate_limit
    throttling_burst_limit = var.throttle_burst_limit
  }
}

# on aws_api_gateway_stage:
# access_log_settings {
#   destination_arn = aws_cloudwatch_log_group.api_access.arn
#   format = jsonencode({
#     requestId     = "$context.requestId"
#     status        = "$context.status"
#     integration   = "$context.integrationStatus"
#     path          = "$context.resourcePath"
#     error         = "$context.error.message"
#     responseLatency = "$context.responseLatency"
#   })
# }
```

Keep `data_trace_enabled = false`. The bodies contain modality, sex, age range and
model scores — that is exactly the data you do not want in a log group with a 14-day
retention and broad read access.

Then alarm on what actually predicts a broken client:

| Alarm | Threshold |
|---|---|
| `AWS/Lambda` `Errors` on `-ingest` | > 0 for 5 min |
| `AWS/ApiGateway` `5XXError` on v1 | > 1% for 5 min |
| `AWS/ApiGateway` `4XXError` | > 20% for 15 min (leaked/rotated key, or app regression) |
| Lambda `Throttles` | > 0 |

Also add `reserved_concurrent_executions` (e.g. 20) to the ingest Lambda as a cost
circuit-breaker, and an `xray_tracing_enabled = true` on the stage if you want traces.

### 4.3 The retraining pipeline is not connected

This is the gap that matters most for the stated goal ("raw bucket for future model
retraining"), and it is a **data-integrity** gap, not a convenience one.

Today `_complete` is written and **nothing consumes it**. Nothing verifies that the files
the app announced actually arrived, that their sizes match `metadata.files[].sizeBytes`,
that the bytes are really WAV/JPEG rather than a renamed blob, or that the exam is
attributable. A partial upload (call 2 fails for file 2 of 3) leaves a silently incomplete
exam in the training prefix that will later be discovered by the training job.

Recommended shape — S3 notification → SQS → validation Lambda:

```mermaid
flowchart LR
    A["S3 ObjectCreated, suffix _complete"] --> B[SQS]
    B --> C[finalize Lambda]
    C -->|all checks pass| D["manifest.json + _validated"]
    C -->|file missing or mismatched| E["quarantine/ + _rejected"]
    B -.->|5 failed attempts| F["DLQ + alarm"]
```

What the finalizer does, per exam:

1. `HEAD` and parse `metadata.json`.
2. For each declared file: `HEAD`, compare `ContentLength` to `sizeBytes`.
3. Sniff magic bytes (`RIFF`…`WAVE`, `FFD8FF`) against the declared `contentType`.
4. Write `manifest.json` (key, size, ETag, verified-at).
5. All good → `_validated` marker under `raw/`. Anything wrong → `_rejected` marker plus a
   copy to `app-uploads/quarantine/<m>/<examId>/`.
6. Delete `_complete` **last**, so a crash re-triggers instead of losing the exam.

Do not "move" verified exams to a `validated/` prefix: S3 has no move, so it would be a
copy plus a delete — doubling storage and breaking every path that assumes `raw/`.

Why SQS rather than invoking the Lambda directly from S3: S3 event notifications retry for a
very short window and then drop, and S3→Lambda is at-least-once with no backpressure. A queue
with a DLQ gives you durable retries, a dead-letter pile you can inspect, and a natural place
to add a second consumer later (metrics, SageMaker Ground Truth import, a shadow-inference
job). If you expect multiple independent consumers, put an SNS topic between S3 and the
queues — but one consumer does not justify it yet.

Terraform pieces needed: `aws_s3_bucket_notification` (filter prefix `app-uploads/raw/`,
suffix `_complete`), `aws_sqs_queue` + `aws_sqs_queue` DLQ + `aws_sqs_queue_redrive_allow_policy`,
`aws_lambda_event_source_mapping` with `function_response_types = ["ReportBatchItemFailures"]`,
and an IAM policy for `s3:GetObject`/`s3:PutObject`/`s3:DeleteObject` on the raw+quarantine
prefixes. Give the *ingest* Lambda nothing new — keep the write path and the verify path
in separate roles.

Two related fixes while you are in there:

- **`quarantine/` is already provisioned and already has a 30-day expiry**
  (`expire_prefixes` in `environments/dev/main.tf`). Use it; right now it is wasted
  configuration.
- **Idempotency of `_complete`**: it is a zero-byte overwrite, which is harmless, but the
  finalizer must tolerate duplicate deliveries. Key its work on `examId` and make every
  step conditional or delete-then-recreate.

### 4.4 Consent and provenance are not recorded

The app has an opt-in (`share_results`) and a disclaimer field, but **the S3 object carries
no proof of consent**: no consent version, no consent timestamp, no terms-version. For a
dataset you intend to retrain on, that is the first thing a reviewer will ask about, and it
cannot be reconstructed after the fact.

Add to `ExamMetadata.toJson()` (client) and require it in `validate_upload_request` (server):

```json
"consent": { "granted": true, "version": "2026-11-01", "grantedAtMs": 1796047000000 }
```

Ship the addition as *optional* server-side for one release so old app versions don't start
failing with 400 mid-batch, then make it required once the install base has updated. A hard
400 would map to `PERMANENT` → `FAILED` (see §1.4), which is a silent data-loss path for
exactly the users who upgraded last.

### 4.5 Presigned POST policy is looser than it needs to be

`generate_presigned_post` currently pins only `key` (auto `starts-with`) and
`content-length-range`. It does not pin `Content-Type`, so a client can store any media type
at any key under its prefix, and there is no client-side integrity check.

```python
post = s3.generate_presigned_post(
    Bucket=bucket,
    Key=key,
    Fields={"Content-Type": f.content_type},
    Conditions=[
        ["content-length-range", 1, MAX_FILE_BYTES],
        ["eq", "$Content-Type", f.content_type],
    ],
    ExpiresIn=PRESIGN_EXPIRY_S,
)
```

Adding `"eq", "$Content-Type"` is a one-line tightening, but it changes what the client must
send: `OkHttpIngestClient` currently sets the part's media type from `contentTypeFor(file)`
but lets OkHttp write the multipart part header — verify on a device that S3 sees the exact
string before enforcing it, or you will convert every upload into a 403 `PERMANENT` failure.

For integrity, `["eq", "$Content-MD5", ...]` (or the newer checksum conditions) is the right
answer, but it requires the app to hash each file before upload. Worth doing for
retraining-grade data; not worth doing if it risks the sync loop.

### 4.6 Lifecycle and retention on `raw/`

`app-uploads/raw/` has **no expiry rule** — correct, since it is your training corpus. But
you should decide, and write down, the intended retention and the deletion path:

- Noncurrent versions already expire after 30 days (`noncurrent_version_expiration_days`),
  so the "oops we overwrote metadata.json" window is bounded.
- Aborted multipart uploads abort after 7 days — relevant because a large failed WAV upload
  leaves parts behind.
- Consider `aws_s3_bucket_lifecycle_configuration` transitioning `raw/` to
  `INTELLIGENT_TIERING` after 30 days. At class-project volumes this saves nothing; it is
  the kind of thing to note in the runbook rather than implement.
- If any of this is health data, add **CloudTrail S3 data events** for the raw + labeled
  prefixes so reads are auditable. They cost per 100k events, so scope them to those two
  prefixes, not the whole bucket.

### 4.7 No CI for the infrastructure repo

`make check` exists (`fmt-check`, `validate`, `check-names`, `check-secrets`, `test`) and
nothing runs it automatically. A GitHub Actions workflow running `make check` on push plus
`terraform plan -detailed-exitcode` against dev (using the OIDC role that `model_release`
already creates) would catch drift and accidental `terraform apply`s. Note the repo's own
convention: `backend.tf` and `terraform.tfvars` are gitignored because they contain the
account ID, so CI must generate them from secrets.

### 4.8 Small correctness notes

- `handler.handler` routes on `event["resource"]` and ignores `httpMethod`. Only `POST` is
  wired, so this is safe today; if anyone adds a `GET` to the same resource it will be
  routed into `create_upload` and fail with a confusing 400. Cheap fix: assert
  `event.get("httpMethod") == "POST"` and return 405 otherwise.
- `complete_upload` probes four modalities with four HEADs. Fine at this scale; if it ever
  gets hot, write the modality into the marker path or index `examId → modality` in the
  outcomes table.
- The Lambda zip is `data.archive_file` over all of `services/`, i.e. both Lambdas ship the
  same zip including the other's code. Harmless, and it keeps one artifact to reason about.
  `.build/` is gitignored correctly.
- Python 3.12 is fine now; check the AWS deprecation calendar before the next academic term.

---

## 5. Cost at class-project scale

| Service | Assumption | Monthly |
|---|---|---|
| KMS CMK | 1 key + a few thousand requests | ~$1.00 |
| S3 | 5 GB raw + requests | ~$0.15 |
| Lambda | 50 exams/day × 3 invocations, 256 MB, ~200 ms | free tier |
| API Gateway REST | <300k requests | ~$1.00 |
| DynamoDB on-demand | negligible | ~$0.00 |
| Secrets Manager | 1 secret | ~$0.40 |
| CloudWatch Logs | a few hundred MB | ~$0.50 |
| **WAF (if added, §4.2)** | 1 WebACL + 1 rule + 1M req | **~$7.00** |

The only line item that is not noise is WAF, which is why it should be behind a
`enable_waf` bool rather than always-on. Total without WAF: **roughly $3/month idle**, plus
pennies per hundred exams.

---

## 6. Summary of what to build next

In dependency order:

1. ~~Deploy dev~~ — **done 2026-12-04**, 84 resources in us-east-2. Remaining setup step:
   subscribe to the alerts topic (§3.3) so a shadow trial's decision email reaches you.
2. **Add API logging + alarms** (§4.2) — one Terraform change, and it is what you will wish
   you had while debugging the first real phone.
3. **Add the finalize pipeline** (§4.3) — S3 → SQS(+DLQ) → Lambda, metadata/manifest
   verification, quarantine on mismatch. This is what makes the raw bucket trustworthy
   enough to retrain on.
4. **Record consent** (§4.4) — client metadata + optional-then-required server validation.
5. **Tighten the POST policy and decide on integrity** (§4.5).
6. **Accept the API-key risk explicitly** (§4.1), or pick Cognito/Play Integrity and write
   the decision down.
