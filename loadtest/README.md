# API load test (k6)

`api-load.js` drives the deployed API at a fixed request rate and reports latency, errors and
throttling. Watch the **AI for Life: load & scaling** Grafana dashboard while it runs
(`infrastructure/grafana/`).

## What it calls (and what it never calls)

| Route | Share | Side effects |
|---|---|---|
| `POST models/{modality}/latest` (`current` or `shadow` slot) | 80 % | none: reads a pointer, returns a presigned URL. 404 = nothing published in that slot (expected). |
| `POST uploads` with `files: []` | 20 % | one tiny `metadata.json` per request at `app-uploads/raw/<modality>/loadtest-<id>/`. No health data, never marked `_complete`, so retraining ignores it. Turn off with `-e UPLOADS=0`. |
| `POST exams/{id}/label` | never | would add training labels and shadow-trial tallies, and can send a real promote/retire dispatch. |

## Setup

1. Install k6 (one time): `winget install k6 --source winget`, then open a new terminal.
2. Get the API URL and key from Terraform (group account profile):
   ```bash
   export AWS_PROFILE=401rgroup
   cd infrastructure/environments/dev
   BASE_URL=$(terraform output -raw api_invoke_url)
   export K6_API_KEY=$(terraform output -raw api_key_value)   # stays in this shell only
   cd ../../..
   ```

## Profiles

| `PROFILE` | Rate | Purpose |
|---|---|---|
| `smoke` (default) | 1 req/s for 30 s | script, key and routes work |
| `steps` | 1 → 3 → 5 req/s, ~7.5 min | latency, cold starts, concurrency as load climbs, under the throttle |
| `throttle` | 5 → 10 → 20 req/s, ~5.5 min | where API Gateway starts returning 429 (usage plan: 5 req/s, burst 10) |
| `scale` | 10 → 50 → 100 req/s, ~9 min | real backend scaling; **only after raising the usage-plan limits** (below) |

```bash
k6 run -e BASE_URL="$BASE_URL" -e PROFILE=smoke loadtest/api-load.js
k6 run -e BASE_URL="$BASE_URL" -e PROFILE=steps loadtest/api-load.js
k6 run -e BASE_URL="$BASE_URL" -e PROFILE=throttle loadtest/api-load.js
```

Save a summary for the report: add `--summary-export loadtest/results/<profile>-<date>.json`.

## Reading the results

- **k6 summary:** `http_req_duration` p95 per route, `throttled_429`, `unexpected_errors`
  (anything other than 200 / expected 404 / 429). Thresholds fail the run if p95 > 1.5 s or
  there are 5+ unexpected errors.
- **Grafana dashboard:** requests/s per route, p95/p99, responses by status (429s), Lambda
  cold starts, estimated concurrency, duration and memory.
- **CloudWatch data source:** `AWS/Lambda` `ConcurrentExecutions` and `Throttles`,
  `AWS/ApiGateway` `Count` / `Latency` / `4XXError`.

## Running `scale`

The usage plan caps every API key at 5 req/s, so `scale` mostly measures 429s unless the cap
is raised. `throttle_rate_limit` / `throttle_burst_limit` are `ingest_api` module variables
(defaults 5 / 10); expose them in `environments/dev`, set e.g. 200 / 400, apply, run `scale`,
then set them back. **Lambda concurrency is the real ceiling:** the group account's limit is **10 concurrent
executions** in us-east-2 (checked 2026-12-11 with `aws lambda get-account-settings`), shared by
every Lambda in the account: API, log forwarder, retrain and digest. At ~1 s per request that is
roughly 10 req/s before Lambda throttles (API returns 5xx/429, and log shipping is delayed).
New accounts start at 10; AWS's default is 1,000. Raise it in **Service Quotas → AWS Lambda →
Concurrent executions** (free; takes hours to days) before running `scale`.

## Cleanup

Uploads leave `loadtest-*` folders. List, then delete them (permanent):

```bash
aws s3 ls s3://<data bucket>/app-uploads/raw/ --recursive | grep /loadtest- | wc -l
for m in heart lung ear skin; do
  aws s3 rm "s3://<data bucket>/app-uploads/raw/$m/" --recursive --exclude "*" --include "loadtest-*"
done
```

The data bucket name is `terraform output -raw data_bucket_name`.
