# Observability — logs to Grafana Loki, load metrics

```
CloudWatch log groups ──subscription filter──▶ log-forwarder Lambda ──HTTPS──▶ Loki ──▶ Grafana
CloudWatch metrics ───────────────────────────────────────────────▶ Grafana (CloudWatch data source)
```

Code: `services/log_forwarder/handler.py`, `infrastructure/modules/observability/`, wired in
`infrastructure/environments/dev/main.tf`. The API Gateway stage also gets JSON access logs and
per-method metrics (`ingest_api` module).

## Turning it on (USER STEP)

1. In `environments/dev/terraform.tfvars` set `loki_url`, e.g. `https://logs-prod-042.grafana.net`
   (the base URL; the full `.../loki/api/v1/push` URL also works). The URL is not a secret.
2. Grafana Cloud needs credentials: the stack's numeric user id plus a Cloud Access Policy
   token (`glc_...`) with `logs:write`. `terraform apply` once (it creates the empty secret),
   then put them in Secrets Manager (never in tfvars or git):
   ```bash
   aws secretsmanager put-secret-value --secret-id ai-for-life-dev/loki-auth \
     --secret-string '{"username":"<user id>","password":"glc_..."}'
   ```
   This sends `Authorization: Basic`. `{"token":"<user id>:glc_..."}` sends
   `Authorization: Bearer <user id>:glc_...` instead; Grafana Cloud accepts both. Optional
   `"tenant"` adds `X-Scope-OrgID` (self-hosted multi-tenant Loki only).
   Then set `loki_auth_enabled = true` and apply again. The forwarder Lambda reads the secret
   at run time; logs go AWS → Grafana Cloud directly, never through a laptop.
3. `manage_sagemaker_log_groups`: leave `false` if any SageMaker job has already run in the
   region (the groups exist); `true` only in a fresh account.
4. Add the `dev-retrain` Lambdas and Glue groups to `extra_log_group_names` once those exist.
5. API Gateway's account-level CloudWatch role is set by this module
   (`manage_apigw_account_role`). Turn it off if someone already manages it in the account.

## Loki labels

| Label | Values |
|---|---|
| `env` | `dev` |
| `source` | `lambda`, `apigateway`, `sagemaker`, `glue`, `eventbridge` |
| `service` | Lambda name without the `ai-for-life-dev-` prefix (`ingest`, `model-dist`, …), `api-gateway`, `sagemaker-trainingjobs`, `sagemaker-processingjobs`, `glue-output`, `glue-error`, `ml-events` |
| `level` | `info`, `warning`, `error`, … (from the Lambda `[LEVEL]` prefix or a JSON `level` field) |
| `kind` | `platform` (Lambda START / END / REPORT lines) or `app` |
| `job` | SageMaker job name (SageMaker sources only) |
| `log_group` | the CloudWatch log group |

## What each service sends

| Source | Log group | What's in it |
|---|---|---|
| Ingest / label Lambda | `/aws/lambda/ai-for-life-dev-ingest` | One JSON line per label (`action`, `examId`, `modality`, `counted`, `decision`), upload requests, validation errors (400s), tracebacks |
| Model distribution Lambda | `…-model-dist` | Phones fetching the current/shadow model pointers |
| Model admin Lambda | `…-model-admin` | Shadow publish, promote, retire actions |
| Trial digest Lambda | `…-trial-digest` | Daily digest runs, SNS sends |
| Trial admin, dispatch Lambdas | `…-trial-admin`, `…-model-release-dispatch` | Trial state changes; registry → dispatch events |
| Retrain trigger / publish (dev-retrain) | `…-retrain-trigger`, `…-model-publish` | Retrain decisions, pipeline starts, publish-on-approval |
| **Every Lambda (platform lines)** | same groups, `kind="platform"` | `REPORT` line per invocation: `Duration`, `Billed Duration`, `Max Memory Used`, `Init Duration` (only on cold starts); `Task timed out` on timeouts |
| API Gateway access logs | `/aws/apigateway/ai-for-life-dev-access` | One JSON line per request: `resourcePath`, `httpMethod`, `status`, `responseLatency`, `integrationLatency`, `integrationStatus`, `apiKeyId`, `errorMessage` (429 = throttled by the usage plan) |
| API Gateway execution logs | `API-Gateway-Execution-Logs_<api-id>/v1` | ERROR-level only. Created by API Gateway on first error; add to `extra_log_group_names` to ship it |
| SageMaker training jobs | `/aws/sagemaker/TrainingJobs` (stream `<job>/algo-1-…`) | stdout/stderr of `train_<modality>.py`: epoch loss and metrics prints, data loading, CUDA / out-of-memory errors, tracebacks |
| SageMaker processing jobs | `/aws/sagemaker/ProcessingJobs` | Prepare / evaluate steps: dataset build output, `evaluation.json` metrics prints, errors |
| SageMaker pipelines, jobs, registry (events) | `/aws/events/ai-for-life-dev-ml-events` | JSON events: pipeline execution status (Executing / Succeeded / Failed), **step** status with `FailureReason`, training/processing job state (incl. `BillableTimeInSeconds`), model package state (PendingManualApproval / Approved / Rejected) |
| Glue curate job (dev-data) | `/aws-glue/jobs/output`, `/aws-glue/jobs/error` | Job driver output and errors; state changes also land in `ml-events` |
| Log forwarder itself | `/aws/lambda/ai-for-life-dev-log-forwarder` | **Not shipped** (would loop); check it in CloudWatch if Loki goes quiet |

SageMaker Pipelines do not write their own log group; their status comes only from the
EventBridge events above. DynamoDB, S3, SNS, Athena and Feature Store do not produce logs here.
Use their **CloudWatch metrics** through Grafana's CloudWatch data source.

## Performance under load (scaling)

The phone runs the models, so **app traffic never reaches SageMaker**. The request path that
has to scale is **API Gateway → Lambda → DynamoDB / S3**. SageMaker scales the *company* side:
more retraining runs and more data.

| Layer | Metric | Where | Watch for |
|---|---|---|---|
| API Gateway | `Count`, `Latency` and `IntegrationLatency` p50/p95/p99, `4XXError`, `5XXError` per method | CloudWatch (per-method now enabled) or access logs | Latency growing with request rate; 429s = usage-plan throttling |
| Lambda | `ConcurrentExecutions`, `Duration` p95, `Throttles`, `Errors`, cold starts | CloudWatch; cold starts from `Init Duration` in Loki | Concurrency near the account limit (1,000 by default); throttles > 0; duration near timeout |
| DynamoDB (on-demand) | `ConsumedRead/WriteCapacityUnits`, `ThrottledRequests`, `SuccessfulRequestLatency`, `TransactionConflict` | CloudWatch | Throttles on traffic spikes (on-demand doubles its limit gradually); transaction conflicts on the trial row (every label updates the same row per trial: hot key) |
| S3 | `PutRequests`, `5xxErrors`, `FirstByteLatency` | CloudWatch request metrics (need enabling per bucket) | 503 Slow Down under high upload rates per prefix |
| SageMaker training | Job duration, `BillableTimeInSeconds`, `CPUUtilization` / `GPUUtilization` / `MemoryUtilization` (namespace `/aws/sagemaker/TrainingJobs`), pipeline wall time, jobs waiting on instance quota | CloudWatch + `ml-events` in Loki | Training time growing with dataset size; quota errors (`ResourceLimitExceeded`) when several modalities retrain at once |
| SageMaker endpoint (only if a hosted/serverless endpoint is added) | `Invocations`, `ModelLatency`, `OverheadLatency`, `ModelSetupTime` (cold start), `Invocation5XXErrors` | CloudWatch | Not in the current design |

### Example LogQL

```logql
# Lambda p95 duration per service (from REPORT lines)
quantile_over_time(0.95, {source="lambda", kind="platform"} |= "REPORT"
  | regexp "\\tDuration: (?P<duration>[0-9.]+) ms" | unwrap duration [5m]) by (service)

# Cold starts per service
sum by (service) (count_over_time({source="lambda", kind="platform"} |= "Init Duration" [5m]))

# API p95 latency per route
quantile_over_time(0.95, {service="api-gateway"} | json | unwrap responseLatency [5m]) by (resourcePath)

# API 5xx and throttled (429) requests per minute
sum by (status) (count_over_time({service="api-gateway"} | json | status=~"5..|429" [1m]))

# Failed SageMaker pipeline steps
{service="ml-events"} | json | detail_currentStepStatus="Failed"

# Errors anywhere
{env="dev", level="error"}
```

To show scaling behavior, run a load test (e.g. k6 or Locust) against `/uploads` and
`/exams/{id}/label` with increasing request rates and watch the dashboard below. Not built yet.

## Grafana dashboard: load & scaling (Loki only)

`infrastructure/grafana/ai-for-life-load.json`, generated by `build_dashboard.py` in the same
folder (edit the script, re-run it, commit both). It needs only the Loki data source, so an
Editor can import it; no CloudWatch data source or Admin needed.

**Import:** Grafana → **Dashboards → New → Import → Upload dashboard JSON file** → pick the
file → choose the Loki data source (`grafanacloud-…-logs`) → **Import**. Re-importing with the
same uid (`ai-for-life-load`) overwrites it.

| Row | Panels | Source |
|---|---|---|
| Summary | API requests, API p95, 5xx rate, 429 count, cold starts, Lambda errors (whole time range) | access logs, REPORT lines, `level` label |
| API Gateway | requests/s per route, p50/p95/p99 latency per route, responses by status, API Gateway vs Lambda time, requests per API key | access logs (`responseLatency`, `integrationLatency`, `status`, `apiKeyId`) |
| Lambda | invocations/s, duration p95, **estimated concurrency**, cold starts, init time, max memory, errors and timeouts, recent error logs | Lambda `REPORT` lines and app logs |
| ML pipeline | SageMaker / Glue state-change events, failed steps / jobs | `ml-events` |

Variables: `env` (default `dev`) and `Lambda` (one or more functions).

"Estimated concurrency" is the sum of invocation durations per minute ÷ 60,000 ms (Little's
law): the average number of executions running at once. It is a log-based stand-in for
CloudWatch `ConcurrentExecutions` until the CloudWatch data source exists; compare it with the
account limit (1,000 by default).

All queries were checked against live Loki data on 2026-12-11 (one `model-dist` request: the
panels showed 3,372 ms API latency, 2,929 ms Lambda duration, 316 ms init, 92 MB memory, which
match the raw log lines). The ML pipeline row stays empty until a pipeline runs.

Not covered without the CloudWatch data source: Lambda throttles, DynamoDB capacity / throttles,
S3 request metrics, SageMaker utilization.

## Grafana CloudWatch data source (metrics)

For metrics that only exist in CloudWatch (Lambda throttles and concurrency, DynamoDB capacity
and throttles, S3 requests, SageMaker utilization). Grafana reads them through a **read-only IAM
role** it assumes (`ai-for-life-dev-grafana-cloudwatch`): no AWS keys are stored in Grafana.
The role trusts Grafana Cloud's AWS account only with our **external ID** (`sts:ExternalId`
condition) and has `CloudWatchReadOnlyAccess` plus `tag:GetResources` and
`ec2:DescribeRegions` / `ec2:DescribeInstances` for the data source's lookups.

1. **Grafana Admin:** Connections → Add new connection → CloudWatch → Add new data source →
   Authentication: **Grafana Assume Role**. Expand *How to create an IAM role for grafana to
   assume* and note the **Grafana account ID** and **External ID** (neither is secret).
2. **USER STEP:** in `environments/dev/terraform.tfvars` set `grafana_external_id`, and set
   `grafana_aws_account_id` if the page shows a different account than `008923505280`. With
   `AWS_PROFILE` set to the group account: `terraform plan` (expect 3 to add, 0 to change or
   destroy), then `terraform apply`, then `terraform output grafana_cloudwatch_role_arn`.
3. **Grafana Admin:** paste that ARN into **Assume Role ARN**, default region `us-east-2`,
   **Save & test**.

### Fallback: access key (used in dev)

On 2026-12-11 Grafana Assume Role kept failing with `AccessDenied ... sts:AssumeRole` even
though the trust policy matched Grafana's account and our external ID exactly, and no attempt
appeared in our CloudTrail (so the refusal seems to be on Grafana's side). Fallback:

1. **USER STEP:** set `grafana_reader_user = true` in tfvars, `terraform plan` (3 to add), apply.
   This creates IAM user `ai-for-life-dev-grafana-reader` with the same read-only permissions.
2. **USER STEP:** IAM console → Users → `ai-for-life-dev-grafana-reader` → Security credentials
   → **Create access key** (use case: *Third-party service*). Never put the key in chat, git,
   tfvars or Terraform.
3. **Grafana Admin:** data source → Authentication **Access & secret key**, paste the key,
   **clear Assume Role ARN**, region `us-east-2`, **Save & test**.

Rotate or delete the key when the project ends (IAM → the user → Security credentials).

## Alerts

Alert rules on these logs and metrics, and how to test each one: [alerts.md](alerts.md).
