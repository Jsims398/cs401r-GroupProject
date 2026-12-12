# Design-doc notes (running log)

Notes for the final detailed design doc: decisions, reasons and open questions that are
**not already written down** in [plan.md](../plan.md), the
[shadow release spec](../superpowers/specs/2026-12-01-shadow-model-release-design.md) or
[architecture.md](architecture.md). Newest first. Add to this as decisions are made.

## 2026-12-11 — Load testing

| Decision / finding | Why | Affects |
|---|---|---|
| Load test with **k6** (`loadtest/api-load.js`), fixed arrival rate, profiles smoke / steps / throttle / scale | Fixed rate shows what happens at a given req/s regardless of response time; profiles separate "under the cap", "at the cap", "past the cap". | `loadtest/` |
| Load only **read-only `models/{modality}/latest`** and **`uploads` with no files**; never the label route | Labels become training data and shadow-trial tallies and can fire a real promote/retire dispatch. Upload test exams are prefixed `loadtest-` and never completed, so retraining skips them; cleanup command in the README. | test design |
| **Usage plan caps each API key at 5 req/s, burst 10** | Protects the backend and cost; first ceiling the app hits. Expected result of the `throttle` profile: 429s above ~5 req/s. | `ingest_api` throttle vars |
| **First load test (steps, 1→5 req/s): 0 errors, p95 ≈ 170 ms, flat with load; cold-start p95 3.4 s** | Evidence: `docs/evidence/load-test-2026-12-11.md`. The API path itself is not the bottleneck under the cap; cold starts are the main latency risk at low traffic. | design doc results |
| **Log forwarder competes with the API for Lambda concurrency** (peaked at 5 vs API 3 + 2, ~8 of the account's 10) | Each log batch invokes the forwarder. Fix: reserved concurrency cap on the forwarder (it queues and retries) + quota increase; production would reserve concurrency for the API Lambdas. | `modules/observability` follow-up |
| **Account Lambda concurrency limit is 10** (us-east-2), shared by all Lambdas incl. the log forwarder | New-account default; it, not SageMaker or DynamoDB, is the real scaling ceiling (~10 req/s at 1 s/request). Production fix: Service Quotas increase to 1,000 + reserved concurrency for the API Lambdas so log shipping/retrain can't starve them. | design doc scaling section |

## 2026-12-11 — Grafana Cloud setup

| Decision / finding | Why | Affects |
|---|---|---|
| Loki is a **Grafana Cloud** stack shared with a teammate (`logs-prod-042`), not self-hosted | Free tier, nothing to run; the team already had a stack. | `loki_url` in tfvars |
| Auth = stack's numeric Loki **user id** + an **access-policy token** with only `logs:write`, one token per project | Least privilege; revoking one project's token doesn't break another. Only org admins can mint tokens, so non-admin teammates must ask an admin. | `ai-for-life-dev/loki-auth` secret |
| Token tested with a manual curl push before storing it (204 + line visible in Explore) | Separates "bad token" from "forwarder bug". | setup steps |
| Terraform runs need the **group AWS account profile**; a run with a personal default profile bootstraps state into the wrong account | Happened once (empty state bucket + lock table created in a personal account). Always set `AWS_PROFILE` and check `aws sts get-caller-identity` first. | README setup |
| Grafana reads CloudWatch through **Grafana Assume Role**: a read-only IAM role (`<prefix>-grafana-cloudwatch`) trusting Grafana Cloud's AWS account with our external ID, created by Terraform only when `grafana_external_id` is set | No long-lived AWS keys stored in Grafana; read-only `CloudWatchReadOnlyAccess` + tag/region lookups; the external ID condition stops other Grafana customers from assuming it. Grafana's account ID is shown per instance on the data source page, so it is a variable (default `008923505280`). | `modules/observability/grafana.tf` |
| **Fallback: read-only IAM user + access key** for the Grafana CloudWatch data source (`<prefix>-grafana-reader`, `grafana_reader_user = true`) | Assume Role was refused (`AccessDenied` on `sts:AssumeRole`) although account ID, external ID and ARN matched and nothing reached our CloudTrail. Trade-off: a long-lived key stored encrypted in Grafana instead of temporary credentials; acceptable for read-only metrics on a class account. Key created by hand so it never enters Terraform state. Production would fix Assume Role with Grafana support. | `modules/observability/grafana.tf` |
| Load dashboard built from **Loki logs only** (access logs + Lambda REPORT lines), kept as JSON in the repo; CloudWatch metrics added later | Works for Editors without a data source an Admin must add; concurrency estimated from summed durations (Little's law). | `infrastructure/grafana/` |
| First apply: 25 add, 7 change, 0 destroy. The 7 changes are the 6 Lambdas redeployed (shared `services/` zip hash changed) + API stage access logs | Expected; no behavior change in existing Lambdas. | apply notes |

## 2026-12-10 — Logs to Grafana + Loki, load metrics

### Decisions

| Decision | Why | Affects |
|---|---|---|
| Team uses **Grafana + Loki** for logs and dashboards | Team choice. | new `observability` module |
| Logs reach Loki through **CloudWatch subscription filters → a small Python forwarder Lambda → Loki push API** | Every AWS service already logs to CloudWatch; one forwarder covers all of them. Written in-repo (no extra dependency, unit-tested) instead of Grafana's Go `lambda-promtail`. Failed pushes raise so Lambda's async retry re-sends. | `services/log_forwarder/`, `modules/observability/` |
| Loki labels kept low-cardinality: `env`, `source`, `service`, `level`, `kind`, `job` (SageMaker only), `log_group` | High-cardinality labels (request IDs, log streams) make Loki slow and costly; those stay in the log line. | forwarder |
| API Gateway **JSON access logs** + **per-method metrics** | Per-request latency and status are the main load evidence for the request path. | `ingest_api` stage |
| **SageMaker / Glue state-change events → a log group** (EventBridge) | SageMaker Pipelines have no log group of their own; step failures and `FailureReason` only come as events. | `modules/observability/` |
| Metrics (DynamoDB, S3, SNS, SageMaker utilization) read through **Grafana's CloudWatch data source**, not Loki | These services emit metrics, not logs. | Grafana setup |
| Loki credentials in **Secrets Manager** (`<prefix>/loki-auth`), set by hand | Same rule as the GitHub token: no secrets in tfvars or git. | forwarder |

### Scaling story (teacher's concern)

The models run on the phone, so app traffic never reaches SageMaker. The request path that
must scale is API Gateway → Lambda → DynamoDB/S3; SageMaker scales the company side (more
retraining runs, more data). Details and metrics: [observability.md](../observability.md).
Known hot spot: every label updates the same DynamoDB trial row per (modality, version pair),
so `TransactionConflict` and throttles on that key are the first thing to watch under load.

### Open

- Teammate reports the label record is sent **every time a model runs**, with ground truth
  filled in later. The code on `main` (`a525bed`) still rejects a label without `truthLabel`
  (`services/ingest/validation.py`). Either the app sends to another route, or the API needs
  to accept truth-less records. **Confirm before building metrics on it.**
- Load test (k6 / Locust) against `/uploads` and `/label` to produce the scaling evidence.
- API Gateway execution-log group name is known only after the first error; add it by hand.

## 2026-12-04 — Label record as a metrics source

A teammate found this record in S3 (sample, ear):
`{examId, modality, truthLabel, truthSource, reviewerId, labeledAtMs, modelVersion,
current: {label, scores}, shadowModelVersion, shadow: {label, scores}}`.

**What it is (checked in code):** the `label.json` written by `services/ingest/labels.py`
(`_write_label_json`) on `POST /exams/{id}/label`. Validation requires `truthLabel`, so it is
written **only when a clinician labels an exam**, not on every model run. Today's path:
`app-uploads/labeled/<m>/<examId>/label.json` (the planned `clinician-review/` folder).

**Consequence for metrics**
- Labeled-only metrics come from this record: accuracy per model, confusion matrices,
  heart sensitivity/specificity, calibration (scores + truth), the four trial counts, splits by
  `truthSource` and `reviewerId`.
- Metrics over **all** runs (agreement rate, confidence drift, class mix, latency, errors) can
  not come from it: labeled exams are a small, non-random subset (clinicians choose what to
  label). They need the telemetry path (one event per model run).
- Score keys differ by modality: softmax classes for ear/skin; independent sigmoid heads for
  heart (`abnormal`, `systolic`, `diastolic`) and lung (`crackle`, `wheeze`). Confidence and
  entropy must be computed per modality type.

**Fields the record lacks** (candidates for the telemetry event): inference time (only
`labeledAtMs`), per-model latency, app version, device model, input-quality features, error flag.

**Observations from the sample**
- `shadow` scores are identical to `current` (`test-shadow` is a copy of `baseline-1`).
  Useful check: alarm when a shadow's scores match current exactly on N exams in a row, which
  means the wrong file was shipped as the shadow.
- `reviewerId` is `"1111"`, which looks like a PIN. The spec says reviewer ID is free text
  (initials) and the PIN is stored only as a salted hash on the phone. **Confirm the app does
  not send the PIN as the reviewer ID.**

## 2026-12-04 — Architecture review (diagram v0.1 → v0.3)

### Decisions

| Decision | Why | Affects |
|---|---|---|
| GitHub Actions workflows (shadow / promote / retire / approve PRs) are a **stretch goal** | Team may not have time; a production system would need them. Without them, model files, registry status and trial rows are updated by hand. | app repo, `model_release` module, OIDC role |
| **Remove the trial admin Lambda** | Its only caller was the GitHub workflows (mark trials superseded / promoted / retired). If the workflows are built later, they can update DynamoDB through the OIDC role or the admin Lambda can come back. | `services/shadow_trials/admin.py`, `ingest_api` module (still present in code) |
| **On-device model monitoring** for both the primary and the shadow model | Shadow models are hidden from users, so the only way to see how they behave in the field is telemetry from the phone. | app (new monitor), API, AWS |
| Telemetry path: app → `POST /telemetry` (same REST API, same API key) → **Telemetry Lambda** → **S3 monitoring bucket** + **Athena/Glue**; Lambda also emits **CloudWatch custom metrics** (EMF) | Team approved Lambda + Athena. S3 is cheap long-term storage, Athena gives SQL for primary-vs-shadow analysis, CloudWatch metrics are what alarms and dashboards attach to. Reuses the existing API Gateway and API key. | `ingest_api` module (new route), new Lambda, new bucket |
| Monitoring bucket is **separate** from the data bucket | Metrics contain no photos or sounds, so they can have their own retention and looser access than the KMS-protected health data. | `storage` module (third instance) |
| S3 data bucket folders by **data category**: `data/`, `model-results/primary/`, `model-results/shadow/`, `clinician-review/` (+ `datasets/`, `processed/`) | Team request. One folder per category makes IAM scoping, lifecycle rules and Athena tables per category simple. Replaces `app-uploads/raw/` and `app-uploads/labeled/`. | `storage` module prefixes, `services/ingest/uploads.py`, `labels.py`, IAM policies, tests |

### Assumptions to confirm

- The phone's clinician review page loads the **raw data stored on the phone**, not from S3.
  If it should fetch from S3 (e.g. reviewing exams from other phones), it needs a read route
  (presigned GET) and the diagram needs that arrow.
- Telemetry uses the same shared API key as ingest (same forged-data risk as labels; see spec §8).

### Open questions

- Telemetry retention in S3 and CloudWatch; cost of custom metric dimensions
  (modality × model version × role).
- Does telemetry respect the app's "share data" setting (default off)? It holds no photos or
  sounds, but the spec ties every upload to that setting.
- Who gets alarm notifications (SNS email to the team?).

### Code changes implied (not done yet)

- Rename data-bucket prefixes in Terraform, Lambdas, IAM and tests.
- Remove the trial admin Lambda and its Terraform, or keep it unused until the workflows exist.
- Add `/telemetry` route, Telemetry Lambda, monitoring bucket, Glue table, Athena workgroup.
- App: on-device monitor and batched telemetry upload.

### Tooling

- Diagram: [architecture.drawio](architecture.drawio), edited in draw.io desktop
  (`winget install JGraph.Draw`). Export with
  `draw.io -x -f png -e -b 10 -o architecture.drawio.png architecture.drawio`; `-e` embeds the
  editable diagram in the PNG.
