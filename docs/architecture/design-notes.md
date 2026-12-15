# Design-doc notes (running log)

Notes for the final detailed design doc: decisions, reasons and open questions that are
**not already written down** in [plan.md](../plan.md), the
[shadow release spec](../superpowers/specs/2026-12-01-shadow-model-release-design.md) or
[architecture.md](architecture.md). Newest first. Add to this as decisions are made.

## 2026-12-14 — Post-deploy tests, ML loop E2E, quality gates, alerts

| Decision / finding | Why | Affects |
|---|---|---|
| **`scripts/verify-api.sh` is the post-deploy smoke + contract test**: every route × {200, 403 no/wrong key, 400 bad body, 413 oversized file, 400 unknown modality, 404 empty slot / unknown exam, 409 changed label}, 67 checks | One script the app's calls already went through; no new tool. Paced at 4 req/s (under the 5 req/s plan). | `scripts/verify-api.sh` |
| **Label route in dev: rejections only, plus one opt-in valid label** (`--with-label`): fixed exam `smoketest-label-0001`, synthetic version `smoketest-1`, **no shadow** | A label with no shadow touches no trial (`counted=false`). The exam is never uploaded, so retraining skips it (`exam_incomplete`). The fixed ID makes re-runs duplicates. The 409 check is refused before anything is written. | test design |
| Contract test also runs **without AWS**: `tests/e2e/api_stub.py` runs the real Lambda handlers behind a fake API Gateway (key check, 403s) on a moto server | Docker/LocalStack was not available. This still tests the handlers' real status codes and bodies, and presigned URLs work for the bundle download check. | `tests/e2e/api_stub.py`, `docs/evidence/api-contract-stub.txt` |
| **The ML loop is proven stage by stage, not in one run.** SageMaker steps run on real AWS only. Retrain-from-labels (stage 3) is **not** driven with synthetic data in dev | LocalStack Community has no SageMaker. 20 synthetic complete exams would land in an immutable training snapshot that is never deleted. Stage 3 is covered by moto tests and the trigger's hourly `wait` decisions. | `docs/e2e-ml-pipeline.md` |
| **Gate verified on real runs (2026-12-10/11):** heart passed (sensitivity +0.14, CI [0.080, 0.208]) → v2 `PendingManualApproval`. Lung, ear and skin were **blocked at Register** although their point estimates rose (CIs cross 0) | Evidence that the gate blocks publishing inside the pipeline: no package means nothing to approve or publish. "Not shown to be better" on small test sets is intended. | `docs/evidence/ml-gate-2026-12-11.md` |
| **Bug: gate reasons did not reach the step's FailureReason** ("AlgorithmError: , exit code: 1"). `mlcommon.fail()` wrote only `/opt/ml/output/failure` (read by Training jobs); now also `/opt/ml/output/message` (Processing) | The pipeline-failed email and the console should say why a candidate was refused. Not verified on AWS until the next blocked run. | `ml/mlcommon` |
| **First-model floors set** (were `{}` in every contract): `baseline-1`'s test metric − 0.10, rounded down to 0.05, on the primary **and every guardrail**. heart sens 0.55 / spec 0.75 / AUC 0.75; lung ICBHI 0.40 / macro-F1 0.25; ear macro-F1 0.85 / acc 0.85; skin macro-F1 0.50 / acc 0.65 / MEL recall 0.40 | Only used when a modality has no champion (all have `baseline-1`), so no current behaviour changes. A floor on every gated metric stops one metric being gamed. **Group to confirm (Q9).** | `ml/contracts/*.json` |
| Gate: a floor naming a metric Evaluate does not compute is now a failed check, not a `KeyError`; a test pins floors = primary + guardrails per modality | Fail closed with a readable reason. | `ml/evaluation/gate.py`, `tests/ml/test_gate_contracts.py` |
| Publish Lambda trusts the registry (does not re-read `gate.passed`) | Only Register creates `source=pipeline` packages and it creates them only after the gate passes. Defense in depth (re-check `evaluation.json` on approval) is a possible later change. | `services/retrain/publish.py` |
| **Alerts are Grafana-managed rules kept as code** (`infrastructure/grafana/alerts.py` → `alerts.json`), routed by `notification_settings` straight to the contact point "AI for Life email" | The Grafana stack is shared with another project, so its notification policy tree is left alone. An Editor can create the rules. Applying them by API needs an Editor service-account token from an org admin; otherwise create them by hand from the JSON. | `docs/alerts.md` |
| Alert set: API 5xx > 1%, 429 spike (> 5 in 5 min), Lambda errors/timeouts (log lines), Lambda `Throttles` > 0, `ConcurrentExecutions` ≥ 8 of 10, log-forwarder `Errors`, SageMaker/Glue failure (`ml-events`), no `env="dev"` logs for 90 min | 4xx are not alerted (404 = "no shadow" is normal traffic). No traffic does not alert. The forwarder's health comes from CloudWatch because its own logs are not shipped. 90 min because the retrain trigger logs hourly. | alert rules |
| **Alert tests use synthetic log lines** (`scripts/trigger-alert.sh`, stream `smoketest-alarm`) for log-based rules; metric rules are tested by flipping the threshold once | Triggering real 5xx, errors or failed pipelines in dev would need breaking things or paying for GPU time. The synthetic lines follow the real shipping path (subscription → forwarder → Loki → rule → email). | `scripts/trigger-alert.sh` |
| **Log forwarder reserved concurrency is a variable, off by default** (`forwarder_reserved_concurrency`, set 2 after the quota increase) | AWS refuses **any** reserved concurrency while the account limit is 10: unreserved concurrency must stay ≥ 10. Order: quota increase (10 → 1,000) first, then set 2 and apply. | `modules/observability` |
| Ship `model-publish` logs (`extra_log_group_names`); `retrain-trigger` was already shipped | Publish decisions on approval belong in Loki next to `ml-events`. `terraform plan`: 1 to add (the subscription filter). | dev tfvars; **applied 2026-12-14** (1 added) |
| Smoke + contract test on dev: **69/69 passed** (`docs/evidence/api-contract-dev-2026-12-14.txt`); every shadow slot answered 404 | First run against the deployed API. | evidence |
| Leftover from earlier: dev has **no shadow models live** (2026-12-14), so labels currently touch no trial | Checked with `e2e-ml-status.sh`. | — |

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
