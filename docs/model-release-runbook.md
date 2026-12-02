# Model release — runbook (real AWS)

Everything in this repo is tested on LocalStack. The steps below touch the real AWS
account and GitHub, so **a person runs them**; automation and AI agents do not.

## 1. Remote state (once)

```bash
bash scripts/bootstrap-state.sh     # state bucket + lock table, writes backend.tf
```

## 2. First apply in dev

```bash
cd infrastructure/environments/dev
cp terraform.tfvars.example terraform.tfvars   # adjust if needed
terraform init
terraform plan     # review: buckets, KMS, IAM, model package groups, dispatch Lambda, OIDC role
terraform apply
```

Cost while idle: about $1/month (KMS key) plus pennies for Lambda/EventBridge/Secrets Manager
(one secret, about $0.40/month).

## 3. GitHub token for dispatches

1. GitHub → Settings → Developer settings → Fine-grained tokens → new token.
   - Repository access: only `Jsims398/cs401r-android-app`.
   - Permissions: Contents read/write, Pull requests read/write (Metadata read is automatic).
2. Store it (never in tfvars, code, or chat):

```bash
aws secretsmanager put-secret-value \
  --secret-id "$(terraform output -raw dispatch_token_secret_arn)" \
  --secret-string '<paste token>'
```

## 4. Let the app repo workflows into AWS (used by P5)

In `Jsims398/cs401r-android-app` → Settings → Secrets and variables → Actions → Variables:
`AWS_MODEL_RELEASE_ROLE_ARN` = `terraform output -raw github_role_arn`.

Only workflows on `main` (including `repository_dispatch`) and `pull_request` events can assume the role
(`github_oidc_subjects` in `modules/model_release`). The dispatch Lambda caches the token per
container: after rotating it, redeploy or wait for new containers.

## 5. Training pipeline contract (Phase 4.3)

When the pipeline registers a model package it must set `CustomerMetadataProperties`:

| Key | Example |
|---|---|
| `modality` | `lung` |
| `artifacts_uri` | `s3://ai-for-life-dev-artifacts/models/lung/7/` |
| `metrics` | `{"accuracy":0.91,"macro_f1":0.88}` (JSON string, max 256 chars) |

and `ModelApprovalStatus = PendingManualApproval`. That event triggers the dispatch.

## 6. Ingest + label API (P3)

After the dev apply (step 2):

```bash
cd infrastructure/environments/dev
terraform output -raw api_invoke_url      # Settings -> API URL in the app
terraform output -raw api_key_value       # Settings -> API key (treat as a secret)
```

Before a real trial, set `trial_n_min`, `trial_n_max`, `trial_p_max` in `terraform.tfvars`
(defaults 50 / 200 / 0.05) and apply again. Wire contract for labels: `docs/api/label-api.md`.
