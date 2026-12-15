# AI for Life — DxAI Data & Model Platform

CS 401R group project. **AI for Life** is a mock company that hosts the data and
model-training platform behind the DxAI screening app (heart, lung, ear, skin).

- **Infrastructure:** Terraform on AWS — S3 (KMS-encrypted), IAM, VPC, SageMaker.
- **Training:** SageMaker Pipelines retrain the four DxAI PyTorch models and export ONNX.
- **Release:** a model that beats the current one opens a PR in the app repo; merging approves it.

Full plan, decisions and task list: **[docs/plan.md](docs/plan.md)**. Data + SageMaker training design: **[docs/architecture.md](docs/architecture.md)**. Automatic retraining: **[docs/retrain-runbook.md](docs/retrain-runbook.md)**.
Ingest API — how the phone uploads to AWS, deploy steps and recommended hardening:
**[docs/ingest-aws-setup.md](docs/ingest-aws-setup.md)**.

## Related repositories

| Repo | Role |
|---|---|
| [`Jsims398/cs401r-android-app`](https://github.com/Jsims398/cs401r-android-app) | Android app (group copy of DxAI-Android). Receives model-update PRs. |
| DxAI (private, local) | Original training code — source for `ml/dxai/` (see [ml/SOURCES.md](ml/SOURCES.md)) |

## Status

| Phase | Scope | Status |
|---|---|---|
| 0 | Repo bootstrap (scripts, LocalStack, Makefile) | ✅ done |
| 1 | Core infrastructure (vpc, kms, storage, iam) | ✅ LocalStack verified · dev apply pending |
| 2 | Manual data upload scripts | ⏳ next |
| 3 | Port ML code | 🟡 3.1 files copied |
| 4 | SageMaker training pipeline | — |
| 4.6 | Automated model-release PRs | 🟡 AWS side done on LocalStack (P2); GitHub workflows in P5 |
| 5 | Ingest + label API (P3) | 🟡 built and LocalStack-verified; app label screen in P4 |

## Repo layout

```
infrastructure/
  modules/            reusable Terraform modules (main.tf, variables.tf, outputs.tf each)
  environments/
    dev/              real AWS (remote state in S3)
    local/            LocalStack (no AWS account needed)
ml/                   training, processing, evaluation, pipeline code (Phase 3–4)
scripts/              bootstrap, secret scan, upload helpers
sample_data/          small test fixtures
tests/                unit / smoke tests
docs/                 plan, architecture notes, evidence/
```

## Prerequisites

| Tool | Why | Install (Windows) |
|---|---|---|
| Terraform ≥ 1.5 | infrastructure | `winget install Hashicorp.Terraform` |
| AWS CLI v2 | credentials, uploads | `winget install Amazon.AWSCLI` |
| Docker Desktop | runs LocalStack | `winget install Docker.DockerDesktop` |
| awslocal | AWS CLI pointed at LocalStack | `pip install awscli-local` |
| make | runs the Makefile targets | `winget install ezwinports.make` (or use Git Bash / WSL) |
| Python 3.12 | ML code, scripts | python.org |

Run shell scripts and `make` from **Git Bash** or WSL, from the repo root.

## Quick start

### Checks (no AWS needed)

```bash
make fmt-check      # Terraform formatting
make validate       # terraform validate on every environment
make check-names    # no hardcoded ai-for-life-<env> names inside modules
make check-secrets  # scan git history for leaked credentials
make venv           # once: .venv with boto3, pytest, moto
make test           # Python unit tests (moto, no AWS calls) + terraform validate
```

### Local (LocalStack)

```bash
make local-validate   # start LocalStack, apply environments/local, save evidence
make local-clean      # destroy + stop LocalStack
make e2e-model-release  # dispatch Lambda on LocalStack -> local GitHub stub
make e2e-ingest-label   # upload + labels through the LocalStack API until one promote dispatch
```

Real-AWS steps (state bucket, first apply, GitHub token) are in
[docs/model-release-runbook.md](docs/model-release-runbook.md) and are run by a person, never by automation.

### Real AWS (dev)

The group AWS account only allows **us-east-2**: an organization service control policy
denies most services in other regions. Make sure your CLI profile uses `us-east-2` (check with
`aws configure get region`). An "explicit deny in a service control policy" error usually
means you are in the wrong region.

```bash
bash scripts/bootstrap-state.sh          # once: tfstate bucket + lock table, writes backend.tf
cd infrastructure/environments/dev
terraform init && terraform plan && terraform apply
```

After a deploy:

- `scripts/verify-api.sh "$BASE" "$KEY"`: smoke + contract test of every API route (200/400/403/404/409/413).
  It runs without AWS against a local stub of the real handlers too:
  `python tests/e2e/api_stub.py`, see the script header.
- [docs/e2e-ml-pipeline.md](docs/e2e-ml-pipeline.md): where each stage of the ML loop is proven, and
  `scripts/e2e-ml-status.sh <modality>` (read-only) for pipeline runs, gate decisions, registry and pointers.
- [docs/alerts.md](docs/alerts.md): Grafana alert rules (as code) and how to trigger each once.

## Conventions

- Resource names are built as `${var.project}-${var.environment}-<thing>` — never hardcoded in modules.
- Every variable and output has a `description` and `type`.
- Only `*.example` files are committed for `backend.tf` and `terraform.tfvars`; the real ones are gitignored.
- No credentials in git. Run `make check-secrets` before pushing.
- Health-style data (WAV/JPG + metadata) lives in S3 only, never in git.
