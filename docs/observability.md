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
`/exams/{id}/label` with increasing request rates and watch the panels above. Not built yet.
