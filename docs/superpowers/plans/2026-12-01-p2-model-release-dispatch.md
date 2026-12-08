# P2 — Model Release Dispatch (AWS → GitHub) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> ## ⛔ HARD RULES — read before every task
> 1. **Never `git push`** — any repo, any branch. Commits stay local.
> 2. **Never run `terraform apply`, `terraform destroy`, or any mutating AWS CLI/SDK call against a real AWS account.** No `terraform plan` against `environments/dev` either (it needs live credentials).
> 3. Allowed: LocalStack (`environments/local`, `make local-validate`), moto, pytest, `terraform fmt`/`validate` (`-backend=false`) on every environment.
> 4. Steps that need a real account are marked **USER STEP** and are **not executed**.
> 5. Work on branch `feat/shadow-release-aws` in `cs401r-GroupProject` (create from `main`); never commit to `main`.

**Goal:** When SageMaker registers a model package as `PendingManualApproval`, AWS sends GitHub a `repository_dispatch` (`model-shadow`) to the app repo, and GitHub Actions can read that model's files and change its approval/stage — all defined in Terraform and proven end-to-end on LocalStack.

**Architecture:** EventBridge rule (SageMaker Model Package State Change, filtered to the 4 DxAI groups and `PendingManualApproval`) → `dispatch` Lambda (Python 3.12, stdlib + boto3) reads model details from the event, the GitHub token from Secrets Manager, and POSTs `repository_dispatch`. A `model_release` Terraform module holds the Lambda, rule, secret (no value), and the GitHub OIDC provider + role. A shared `services/common/github.py` is reused by P3.

**Tech Stack:** Terraform ≥1.5 / AWS provider ~>5, LocalStack 4 Community, Python 3.12, boto3, pytest, moto 5.

**Spec:** `docs/superpowers/specs/2026-12-01-shadow-model-release-design.md` (5.1 flow, 5.4 "GitHub token", "Registry state", 5.6 table). Overview: `docs/superpowers/plans/2026-12-01-shadow-model-release-overview.md`. Existing tasks: `docs/plan.md` 1.6, 4.2, 4.6.2–4.6.4, 4.6.7.

## Global Constraints

- Hard rules above.
- Names `"${var.project}-${var.environment}-<thing>"`; no `ai-for-life-<env>` literals in `modules/` (`make check-names`).
- Every Terraform variable/output has `description` + `type`; feature flags are bools used with `count`.
- GitHub token lives only in Secrets Manager; Terraform creates the secret **without** a value. Never in tfvars, code, tests, or logs. Tests use the literal fake `"test-token"`.
- Lambda code: Python 3.12, stdlib + boto3 only (no vendored deps). HTTP via `urllib.request`.
- Model package groups: `${project}-${environment}-{heart,lung,ear,skin}`.
- Event contract the Phase 4.3 pipeline must honour — model package `CustomerMetadataProperties`: `modality` (heart|lung|ear|skin), `artifacts_uri` (`s3://<artifacts>/models/<modality>/<version>/`), `metrics` (JSON string, ≤ 256 chars, e.g. `{"accuracy":0.91,"macro_f1":0.88}`).
- `repository_dispatch` payload (`event_type: "model-shadow"`): `client_payload = {modality, version, package_arn, artifacts_uri, metrics}` (`metrics` parsed to an object).
- `make check` must pass at the end of every task.

## Review Focus

1. Event for a package that is already `Approved`/`Rejected`, or from another group → no dispatch. (Task 3 tests.)
2. `metrics` missing or not valid JSON → still dispatches, `metrics: {}`, warning logged (a bad metric must not block release). (Task 3 test.)
3. GitHub returns 401/404/5xx or times out → Lambda raises (so EventBridge retries) and logs status without the token. (Task 2 tests.)
4. Token never appears in logs or exception text. (Task 2 test `error_message_excludes_token`.)
5. LocalStack apply → destroy → apply again works (no leftover resources break re-runs). (Task 5 step.)

---

### Task 1: Python test harness and LocalStack services

**Files:**
- Create: `services/__init__.py`, `services/common/__init__.py`, `services/requirements-dev.txt` (`boto3`, `pytest`, `moto[s3,dynamodb,secretsmanager,events,sagemaker]>=5,<6`)
- Create: `tests/services/conftest.py` (sets `AWS_DEFAULT_REGION=us-east-1`, fake `AWS_ACCESS_KEY_ID/SECRET=testing` before boto3 import), `tests/services/test_harness.py`
- Create: `pytest.ini` (`testpaths = tests`, `pythonpath = .`)
- Modify: `Makefile` — `venv` target (`python -m venv .venv && .venv/Scripts/pip install -r services/requirements-dev.txt` on Windows; `.venv/bin` elsewhere), `test` target (`.venv` python `-m pytest -q`); add `test` to `check`
- Modify: `docker-compose.yml` — `SERVICES=s3,iam,sts,kms,ec2,lambda,events,dynamodb,secretsmanager,logs,apigateway`, mount `/var/run/docker.sock:/var/run/docker.sock` (Lambda containers), `LAMBDA_DOCKER_FLAGS=--add-host=host.docker.internal:host-gateway`
- Modify: `infrastructure/environments/local/versions.tf` — add endpoints `lambda, events, dynamodb, secretsmanager, logs, apigateway, cloudwatchlogs`

- [ ] **Step 1:** Create branch `git checkout -b feat/shadow-release-aws`.
- [ ] **Step 2: Failing test** `test_moto_s3_roundtrip` (mock_aws: create bucket, put/get object, assert bytes). Run `make test` → FAIL (no venv / moto).
- [ ] **Step 3:** `make venv`, then `make test` → PASS.
- [ ] **Step 4:** `make local-validate` → PASS (existing 36 resources still apply on expanded LocalStack); `make check` → PASS.
- [ ] **Step 5: Commit** `chore: add python test harness and lambda-capable localstack`

---

### Task 2: GitHub dispatch client

**Files:**
- Create: `services/common/github.py`, `services/common/secrets.py`
- Test: `tests/services/test_github.py`, `tests/services/test_secrets.py`

**Interfaces:**
- Produces:
  - `class GitHubError(Exception)` — message `"GitHub dispatch failed: HTTP <status>"` or `"GitHub dispatch failed: <reason>"`; never contains the token.
  - `def send_dispatch(repo: str, event_type: str, payload: dict, token: str, api_url: str = "https://api.github.com", timeout_s: float = 10.0, opener=urllib.request.urlopen) -> None` — POST `{api_url}/repos/{repo}/dispatches`, headers `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: ai-for-life-model-release`; body `{"event_type", "client_payload"}`; success = HTTP 204; anything else / `URLError` / timeout → `GitHubError`. `repo` must match `^[\w.-]+/[\w.-]+$` else `ValueError`.
  - `def get_secret_string(secret_arn: str, client=None) -> str` — cached per ARN for the Lambda container's life; empty or missing value → `RuntimeError("secret has no value: set it before enabling dispatch")`.

- [ ] **Step 1: Failing tests** (fake `opener` capturing the `Request`):
  - `posts_expected_url_headers_body` — URL `https://api.github.com/repos/o/r/dispatches`, JSON body equals `{"event_type":"model-shadow","client_payload":{"a":1}}`, `Authorization == "Bearer test-token"`
  - `http_204_succeeds`; `http_401_raises_GitHubError_with_status`; `url_error_raises_GitHubError`
  - `error_message_excludes_token` — for 401 and URLError, `"test-token" not in str(e)`
  - `bad_repo_raises_ValueError` (`"o/r/../x"`)
  - secrets: `returns_value` (moto), `cached_second_call` (count `GetSecretValue` via a wrapping client), `empty_secret_raises`
- [ ] **Step 2:** `make test` → FAIL (import errors).
- [ ] **Step 3:** Implement both modules per Interfaces.
- [ ] **Step 4:** `make test` → PASS.
- [ ] **Step 5: Commit** `feat: add GitHub repository_dispatch client and secret reader`

---

### Task 3: Dispatch Lambda

**Files:**
- Create: `services/model_release/__init__.py`, `services/model_release/dispatch.py`
- Create: `tests/services/fixtures/model_package_state_change.json` (synthetic EventBridge event: `source "aws.sagemaker"`, `detail-type "SageMaker Model Package State Change"`, `detail` = DescribeModelPackage shape with `ModelPackageGroupName "ai-for-life-local-lung"`, `ModelPackageVersion 7`, `ModelPackageArn`, `ModelApprovalStatus "PendingManualApproval"`, `CustomerMetadataProperties {modality, artifacts_uri, metrics}`)
- Test: `tests/services/test_dispatch.py`

**Interfaces:**
- Consumes: `send_dispatch`, `get_secret_string` (Task 2).
- Produces: `def handler(event: dict, context) -> dict` returning `{"dispatched": bool, "reason": str}`. Env: `GITHUB_REPO`, `GITHUB_TOKEN_SECRET_ARN`, `GITHUB_API_URL` (optional), `MODEL_GROUPS` (comma-separated allowed group names).
  - Skip (`dispatched: false`) when status ≠ `PendingManualApproval` (`reason "status <X>"`) or group not in `MODEL_GROUPS` (`reason "group <X> not managed"`).
  - `modality` missing/invalid or `artifacts_uri` not `s3://…/models/<modality>/…` → `ValueError` (bad pipeline contract; fails loudly).
  - Sends `event_type "model-shadow"`, payload per Global Constraints; `version` as string.
  - Logs one JSON line `{"action":"dispatch","modality","version","package_arn"}` — no token, no payload metrics.

- [ ] **Step 1: Failing tests** (monkeypatch `send_dispatch` and `get_secret_string`):
  - `pending_package_dispatches_model_shadow` — captured repo, `event_type == "model-shadow"`, payload `{"modality":"lung","version":"7","package_arn":…,"artifacts_uri":"s3://…/models/lung/7/","metrics":{"accuracy":0.91}}`
  - `approved_status_skipped`, `unknown_group_skipped`
  - `bad_metrics_json_dispatches_empty_metrics_and_warns`
  - `missing_modality_raises`, `artifacts_uri_wrong_modality_raises`
  - `github_error_propagates` (so EventBridge/Lambda retry)
- [ ] **Step 2:** `make test` → FAIL.
- [ ] **Step 3:** Implement `handler`.
- [ ] **Step 4:** `make test` → PASS.
- [ ] **Step 5: Commit** `feat: add model-release dispatch lambda`

---

### Task 4: `model_release` and `ml_pipeline` Terraform modules

**Files:**
- Create: `infrastructure/modules/model_release/{main,variables,outputs}.tf`
- Create: `infrastructure/modules/ml_pipeline/{main,variables,outputs}.tf`
- Modify: `infrastructure/environments/dev/{main,variables,outputs}.tf`, `terraform.tfvars.example`
- Modify: `infrastructure/environments/local/{main,outputs}.tf`
- Modify: `.gitignore` (`infrastructure/**/.build/`)

**Interfaces:**
- `ml_pipeline` (dev only; SageMaker not in LocalStack): inputs `project, environment, modalities (list(string), default 4)`; creates `aws_sagemaker_model_package_group` per modality; outputs `model_package_group_names (list)`, `model_package_group_arns (list)`.
- `model_release` inputs: `project, environment, github_repo (string, "owner/name"), model_group_names (list(string)), artifacts_bucket_arn, kms_key_arn, services_source_dir (string), enable_github_oidc (bool, default true), github_api_url (string, default "https://api.github.com")`.
  - `aws_secretsmanager_secret` `${prefix}-github-dispatch-token` (no `aws_secretsmanager_secret_version`).
  - `archive_file` zip of `services_source_dir` → `.build/services.zip`; `aws_lambda_function` `${prefix}-model-release-dispatch`, handler `model_release.dispatch.handler`, runtime `python3.12`, timeout 30, env per Task 3.
  - Lambda role: `logs:*` on its log group, `secretsmanager:GetSecretValue` on the secret only.
  - `aws_cloudwatch_event_rule`: `source ["aws.sagemaker"]`, `detail-type ["SageMaker Model Package State Change"]`, `detail.ModelPackageGroupName = model_group_names`, `detail.ModelApprovalStatus ["PendingManualApproval"]`; target the Lambda; `aws_lambda_permission` for `events.amazonaws.com`.
  - If `enable_github_oidc`: `aws_iam_openid_connect_provider` (`token.actions.githubusercontent.com`, client `sts.amazonaws.com`) and role `${prefix}-GitHubModelRelease` trusted only for `repo:${github_repo}:*` with `aud = sts.amazonaws.com`; policy: `s3:GetObject` on `${artifacts}/models/*`, `s3:ListBucket` on artifacts with prefix `models/`, `kms:Decrypt`, `sagemaker:DescribeModelPackage` + `sagemaker:UpdateModelPackage` on the given groups' packages (`arn:…:model-package/<group>/*`).
  - Outputs: `dispatch_function_name`, `dispatch_token_secret_arn`, `event_rule_name`, `github_role_arn` (null when OIDC off).
- Environments: dev wires `ml_pipeline` → `model_release.model_group_names`; local passes names built from the convention (`[for m in ["heart","lung","ear","skin"] : "${var.project}-${var.environment}-${m}"]`), `enable_github_oidc = false` if LocalStack rejects the OIDC provider (decide in Step 3, ledger it).

- [ ] **Step 1: Failing check** — add a `tests/infra/test_model_release_tf.py` that runs `terraform -chdir=infrastructure/environments/local validate` and asserts the local env declares output `dispatch_function_name` (parse `outputs.tf`). Run → FAIL.
- [ ] **Step 2:** Implement modules and wiring.
- [ ] **Step 3:** `make fmt && make check` → PASS (fmt-check, validate all envs, check-names, check-secrets, test).
- [ ] **Step 4: Commit** `feat: add model_release and ml_pipeline terraform modules`

---

### Task 5: LocalStack end-to-end dispatch

**Files:**
- Create: `tests/e2e/github_stub.py` — stdlib `http.server` on `0.0.0.0:8765`; records each `POST /repos/<o>/<r>/dispatches` (headers + JSON) to `tests/e2e/.out/dispatches.jsonl`; replies 204.
- Create: `scripts/e2e-model-release.sh` — requires LocalStack up and `environments/local` applied; sets the secret to `test-token` via `awslocal secretsmanager put-secret-value`; starts the stub; `awslocal lambda invoke` the dispatch function with the fixture event (EventBridge refuses `aws.*` sources from `put-events`, so the rule match is checked separately with `awslocal events test-event-pattern` using the rule's pattern + fixture); asserts one recorded dispatch with `event_type model-shadow`; writes `docs/evidence/model-release-e2e.txt`.
- Modify: `Makefile` — `e2e-model-release` target; local env passes `github_api_url = "http://host.docker.internal:8765"`
- Modify: `.gitignore` (`tests/e2e/.out/`)

- [ ] **Step 1:** Run `make e2e-model-release` before implementing the script → FAIL (target missing).
- [ ] **Step 2:** Implement stub + script + target.
- [ ] **Step 3:** `make local-validate && make e2e-model-release` → PASS; evidence file shows pattern match `true`, Lambda `{"dispatched": true, …}`, one stub record with `Authorization: Bearer test-token`.
- [ ] **Step 4:** Re-run check: `make local-destroy && make local-validate && make e2e-model-release` → PASS.
- [ ] **Step 5: Commit** `test: add localstack end-to-end check for model-release dispatch`

---

### Task 6: Docs and user steps

**Files:**
- Modify: `docs/plan.md` — tick 4.2 (module only), 4.6.2, 4.6.3, 4.6.4, 4.6.7; note 1.6 and real-token setup as user steps
- Modify: `README.md` — `make venv`, `make test`, `make e2e-model-release`; status table
- Create: `docs/model-release-runbook.md` — the user steps below, verbatim

**USER STEPS (not executed by the agent):**
1. `bash scripts/bootstrap-state.sh` (creates state bucket + lock table in the real account).
2. `cd infrastructure/environments/dev && terraform init && terraform plan` — review, then `terraform apply`.
3. Create a fine-grained GitHub token (only `Jsims398/cs401r-android-app`; `Contents: read/write`, `Pull requests: read/write`) and store it: `aws secretsmanager put-secret-value --secret-id <dispatch_token_secret_arn> --secret-string <token>`.
4. Add `github_role_arn` output to the app repo as Actions variable `AWS_MODEL_RELEASE_ROLE_ARN` (used by P5 workflows).

- [ ] **Step 1:** Write docs. **Step 2:** `make check` → PASS. **Step 3: Commit** `docs: model-release runbook and status`
