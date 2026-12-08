# P3 — Ingest + Label API and Shadow Trial Scoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> ## ⛔ HARD RULES — read before every task
> 1. **Never `git push`** — any repo, any branch. Commits stay local.
> 2. **Never run `terraform apply`, `terraform destroy`, or any mutating AWS CLI/SDK call against a real AWS account.** No `terraform plan` against `environments/dev`.
> 3. Allowed: LocalStack (`environments/local`), moto, pytest, `terraform fmt`/`validate`.
> 4. Steps that need a real account are marked **USER STEP** and are **not executed**.
> 5. Same branch as P2: `feat/shadow-release-aws` in `cs401r-GroupProject`. P2 Tasks 1–2 must be complete first (test harness, LocalStack services, `services/common/github.py`, `services/common/secrets.py`).

**Goal:** The app can upload exams (existing ingest contract) and clinician labels to AWS; AWS stores labels as training data, scores current vs shadow model per version pair, and when the rule decides, sends exactly one `model-promote` or `model-retire` dispatch to GitHub.

**Architecture:** API Gateway REST API (API key + usage plan) → one Python 3.12 Lambda (`ingest.handler.handler`) routing `POST /uploads`, `POST /uploads/{examId}/complete`, `POST /exams/{examId}/label`. Pure logic lives in `services/shadow_trials/` (labels, scoring, McNemar, decision). DynamoDB holds per-exam outcomes and per-pair trial rows; a transaction keeps them consistent on relabel. A small `trial_admin` Lambda lets P5 workflows mark rows `superseded/promoted/retired`.

**Tech Stack:** Terraform ≥1.5 / AWS ~>5, LocalStack 4 Community, Python 3.12, boto3, pytest, moto 5.

**Spec:** `docs/superpowers/specs/2026-12-01-shadow-model-release-design.md` §5.3 (label payload), §5.4 (label Lambda, tally), §5.5 (scoring + rule + states), §8 (risks). App wire contract for uploads: `cs401r-android-app/docs/api/ingest-api.md` (binding; do not change it).

## Global Constraints

- Hard rules above.
- Terraform conventions as P2 (names from `var.project`/`var.environment`, described/typed vars, `make check` green each task).
- Lambda code: stdlib + boto3 only.
- Errors: JSON `{"error": "<message>"}`; 400 invalid input, 404 unknown exam (complete only), 409 label conflict, 413 file too large, 500 never leaks internals. No health data in logs (log examId, modality, outcome only).
- Upload limits (from the app contract): ≤10 files, each 1..26 214 400 bytes, presigned POST expiry 300 s, modality ∈ heart|lung|ear|skin, S3 key `app-uploads/raw/<modality>/<examId>/<name>`, server writes `metadata.json` there, both API calls idempotent.
- Allowed truth labels (match the app's shown labels exactly, case-sensitive):
  - heart: `normal`, `refer`
  - lung: `normal`, `crackle`, `wheeze`, `both`
  - ear: `AOM`, `Cerumen`, `COM`, `Myringosclerosis`, `Normal`, `not_listed`
  - skin: `AKIEC`, `BCC`, `BKL`, `DF`, `MEL`, `NV`, `VASC`, `not_listed`
- `truthSource` ∈ `confirmed`|`review`. `reviewerId` 1–64 chars `[A-Za-z0-9 ._-]`. `examId` `^[A-Za-z0-9-]{8,64}$`. Versions 1–64 chars `[A-Za-z0-9._-]`.
- Rule config via Lambda env from Terraform variables: `N_MIN` (default 50), `N_MAX` (200), `P_MAX` (0.05). Local env uses `6 / 10 / 0.05`.
- Trial states: `open` → `decided` → `promoted | retired`; any → `superseded`. Only `open` rows count labels.
- Dispatch payload (`model-promote` / `model-retire`): `{modality, current_version, shadow_version, n, both_right, only_current_right, only_shadow_right, both_wrong, p_value, by_source: {confirmed: {...4 counts}, review: {...}}, by_reviewer: {<id>: {n, only_current_right, only_shadow_right}}}`.

## Review Focus

1. Same label posted twice (app retry) → 200, counted once. (Task 4 test `repeat_identical_label_counts_once`.)
2. Two labels for the same pair arriving concurrently near the threshold → exactly one dispatch. (Task 4 test `decision_fires_once_under_race`.)
3. Label for an exam whose pair row is `decided`/`superseded` → stored in S3 as training data, not counted, 200. (Task 4 test.)
4. Exam labeled with no shadow result → stored, no trial row created. (Task 4 test.)
5. GitHub dispatch fails after the row was set `decided` → row is not stuck: status reverts to `open` so the next label retries. (Task 4 test `dispatch_failure_reopens_row`.)

---

### Task 1: Labels, scoring and McNemar (pure logic)

**Files:**
- Create: `services/shadow_trials/__init__.py`, `labels.py`, `scoring.py`
- Test: `tests/services/test_scoring.py`

**Interfaces:**
- `labels.ALLOWED: dict[str, tuple[str, ...]]` (Global Constraints list); `labels.NOT_LISTED = "not_listed"`.
- `scoring.Outcome` = `Literal["both_right","only_current_right","only_shadow_right","both_wrong"]`.
- `scoring.outcome(truth: str, current_label: str, shadow_label: str) -> Outcome` — a model is right iff its label == truth; `not_listed` makes both wrong.
- `scoring.mcnemar_exact_p(b: int, c: int) -> float` — two-sided exact binomial: `n=b+c`; `n==0 → 1.0`; else `min(1.0, 2 * Σ_{k=0}^{min(b,c)} C(n,k) / 2**n)` (use `math.comb`, integer arithmetic until the final division).
- `scoring.Rule(n_min: int, n_max: int, p_max: float)`; `scoring.decide(counts: dict, rule) -> Literal["open","promote","retire"]` with counts keys = the four outcomes. `n` = sum of the four. Promote if `n >= n_min and only_shadow_right > only_current_right and mcnemar_exact_p(only_current_right, only_shadow_right) < p_max`; else retire if `n >= n_max`; else open.

- [ ] **Step 1: Failing tests:**
  - `outcome` all four cases + `not_listed` → `both_wrong`
  - `mcnemar(10, 1) == 0.01171875`; `mcnemar(5, 5) == 1.0`; `mcnemar(0, 0) == 1.0`; `mcnemar(0, 6) == 0.03125`; `mcnemar(1, 10) == mcnemar(10, 1)`
  - `decide`: below `n_min` → open; `n_min` reached, shadow better, p 0.03125 < 0.05 → promote (`{both_right:0, only_current_right:0, only_shadow_right:6, both_wrong:0}`, rule 6/10/0.05); shadow better but p ≥ p_max and `n < n_max` → open; same at `n >= n_max` → retire; current better at `n_max` → retire
- [ ] **Step 2:** `make test` → FAIL. **Step 3:** Implement. **Step 4:** `make test` → PASS. **Step 5: Commit** `feat: add shadow trial scoring and McNemar rule`

---

### Task 2: Request validation

**Files:**
- Create: `services/ingest/__init__.py`, `services/ingest/validation.py`
- Test: `tests/services/test_validation.py`

**Interfaces:**
- `class BadRequest(Exception)` (message is user-safe), `class TooLarge(BadRequest)`.
- `validate_upload_request(body: dict) -> UploadRequest` (`UploadRequest(exam_id, modality, metadata: dict, files: list[FileSpec(name, content_type, size_bytes)])`) — rules from Global Constraints; file name `^[A-Za-z0-9._-]{1,128}$`, unique; `files: []` allowed; size > 26 214 400 → `TooLarge`.
- `validate_label(exam_id: str, body: dict) -> LabelRequest` (`exam_id, modality, truth_label, truth_source, reviewer_id, labeled_at_ms, model_version, current_label, shadow_version | None, shadow_label | None`) — `shadow` and `shadowModelVersion` must be both present or both absent; `current.label`/`shadow.label` must be in `ALLOWED[modality]` minus `not_listed`.

- [ ] **Step 1: Failing tests:** valid upload; 11 files → BadRequest; size 26 214 401 → TooLarge; `../x.wav` name → BadRequest; duplicate names → BadRequest; unknown modality → BadRequest; valid label with shadow; valid label without shadow; `truthLabel "aom"` for ear → BadRequest (case-sensitive); shadow label without version → BadRequest; reviewerId 65 chars → BadRequest; bad examId → BadRequest.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** `feat: validate ingest and label requests`

---

### Task 3: Upload routes (existing app contract)

**Files:**
- Create: `services/ingest/uploads.py`, `services/ingest/handler.py`
- Test: `tests/services/test_uploads.py`

**Interfaces:**
- Consumes: `validate_upload_request` (Task 2).
- `uploads.create_upload(req: UploadRequest, s3, bucket: str) -> dict` → `{"examId", "uploads": [{"name","url","fields"}]}`; writes `app-uploads/raw/<m>/<examId>/metadata.json` (server-side, JSON of `req.metadata` plus `examId`); presigned POST per file: key as contract, `Conditions [["content-length-range", 1, 26214400]]`, `ExpiresIn 300`.
- `uploads.complete_upload(exam_id: str, s3, bucket: str) -> dict` → `{"examId","status":"complete"}`; finds the modality by `HEAD .../<m>/<examId>/metadata.json` across the 4 modalities; writes `_complete` marker; none found → 404.
- `handler.handler(event, context) -> dict` — API Gateway proxy routing on `resource` + `httpMethod`; parses JSON body (invalid → 400); maps `BadRequest→400`, `TooLarge→413`, `NotFound→404`, `LabelConflict→409`, other → 500 `{"error":"internal error"}` (logged with examId only). S3 client: regional endpoint `https://s3.<region>.amazonaws.com` with `addressing_style: virtual`, overridable by env `S3_ENDPOINT_URL` (LocalStack). Env: `DATA_BUCKET`.

- [ ] **Step 1: Failing tests** (moto): create returns one target per file with key `app-uploads/raw/heart/<id>/heart_1_raw.wav` and the length condition in `fields["policy"]` (base64-decode, assert); `metadata.json` written; repeat create → 200, same keys; `files: []` → `uploads: []`; complete after create → 200 + marker; complete unknown exam → 404; handler: bad JSON → 400, unknown route → 404, internal exception → 500 body has no stack text.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** `feat: add ingest upload routes`

---

### Task 4: Label route, trial tally and decision dispatch

**Files:**
- Create: `services/shadow_trials/store.py`, `services/ingest/labels.py`
- Modify: `services/ingest/handler.py` (route `POST /exams/{examId}/label`)
- Test: `tests/services/test_label_flow.py`

**Interfaces:**
- Consumes: `validate_label` (Task 2), `outcome`, `decide`, `mcnemar_exact_p`, `Rule` (Task 1), `send_dispatch`, `get_secret_string` (P2 Task 2).
- DynamoDB tables (names from env `OUTCOMES_TABLE`, `TRIALS_TABLE`):
  - outcomes: PK `examId`; attrs `modality, pair ("<current>#<shadow>"), outcome, truthSource, reviewerId, truthLabel`; GSI `pair-index` (PK `pair`).
  - trials: PK `modality`, SK `pair`; attrs the four counters (N), `status` (S, default `open`).
- `store.record_outcome(ddb, req: LabelRequest, outcome) -> Literal["counted","duplicate","not_counted"]` — one `TransactWriteItems`:
  - Put outcome item with condition `attribute_not_exists(examId) OR (truthSource = review AND :new = confirmed)`; identical repeat (same label+source+reviewer) → `"duplicate"` without writes; locked conflict → raise `LabelConflict` (409).
  - Update trial row (create if missing, `status` default `open`) with `ADD <new outcome> 1` and, on relabel, `ADD <old outcome> -1`, condition `status = open` (or row absent). If the condition fails (row not open) → retry the transaction with only the outcome Put → `"not_counted"`.
- `store.try_decide(ddb, modality, pair, rule) -> Decision | None` — consistent read of the row; `decide(...)`; if not `open`, conditional update `status open → decided`; on success build the dispatch payload (query `pair-index` for `by_source` / `by_reviewer`) and return it; on condition failure return `None` (someone else decided).
- `store.reopen(ddb, modality, pair)` — `decided → open` (used when dispatch fails).
- `labels.post_label(exam_id, body, deps) -> dict` — validate; write `app-uploads/labeled/<m>/<examId>/label.json` (always, also when not counted); if no shadow → `{"examId","counted":false}`; else record + try_decide; on decision `send_dispatch(GITHUB_REPO, "model-promote"|"model-retire", payload, token)`; dispatch error → `reopen` then re-raise (500, client retries later); returns `{"examId","counted": bool, "decision": "open"|"promote"|"retire"}`.

- [ ] **Step 1: Failing tests** (moto DynamoDB + S3, fake `send_dispatch`), rule 6/10/0.05:
  - `label_without_shadow_stored_not_counted` — S3 `label.json` exists, no trials row
  - `label_with_shadow_counts_outcome`
  - `repeat_identical_label_counts_once`
  - `review_then_confirmed_moves_count` — review `AOM` (shadow right) then confirmed `COM` (current right): counters end `only_current_right=1, only_shadow_right=0`
  - `confirmed_then_review_is_409`; `confirmed_then_different_confirmed_is_409`
  - `six_shadow_wins_dispatch_model_promote_once` — 6th label → one `model-promote` call, payload `n=6, only_shadow_right=6, p_value=0.03125`, `by_source.review`, `by_reviewer`
  - `ten_labels_no_win_dispatch_model_retire`
  - `decided_row_stores_but_not_counted` — 7th label after decision: S3 written, counters unchanged, no second dispatch
  - `decision_fires_once_under_race` — call `try_decide` twice for the same row state → exactly one non-None
  - `dispatch_failure_reopens_row` — fake dispatch raises → response 500, row `open`; next label dispatches
  - `superseded_row_not_counted`
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** `feat: add label route with shadow trial tally and decision dispatch`

---

### Task 5: Trial admin Lambda (for P5 workflows)

**Files:**
- Create: `services/shadow_trials/admin.py`
- Test: `tests/services/test_trial_admin.py`

**Interfaces:**
- `admin.handler(event, context) -> dict` — event `{"action": "supersede"|"mark_promoted"|"mark_retired", "modality": str, "pair": str}`.
  - `supersede`: every row for `modality` with status `open|decided` and `pair != event.pair` → `superseded`; returns `{"superseded": [pairs]}`.
  - `mark_promoted` / `mark_retired`: `decided → promoted|retired` (conditional; wrong state → `{"ok": false, "status": <current>}`).
  - Unknown action / bad modality → `ValueError`.

- [ ] **Step 1: Failing tests:** supersede leaves the given pair untouched and flips others; `mark_promoted` on `decided` → ok; on `open` → `ok:false`; bad action raises.
- [ ] **Step 2–4:** FAIL → implement → PASS. **Step 5: Commit** `feat: add trial admin lambda`

---

### Task 6: `ingest_api` Terraform module

**Files:**
- Create: `infrastructure/modules/ingest_api/{main,variables,outputs}.tf`
- Modify: `infrastructure/environments/{local,dev}/{main,variables,outputs}.tf`, `dev/terraform.tfvars.example`
- Modify: `infrastructure/modules/model_release/` — output `github_role_name`; env `main.tf` attaches `lambda:InvokeFunction` on `trial_admin` to that role (dev only, OIDC on)

**Interfaces:**
- Inputs: `project, environment, data_bucket_arn, data_bucket_name, kms_key_arn, services_source_dir, github_repo, github_token_secret_arn, github_api_url, n_min (number, 50), n_max (number, 200), p_max (number, 0.05), throttle_rate_limit (number, 5), throttle_burst_limit (number, 10), s3_endpoint_url (string, "")`.
- Creates: 2 DynamoDB tables (PAY_PER_REQUEST, SSE on, point-in-time recovery on in dev via `enable_pitr` bool); Lambdas `${prefix}-ingest` (`ingest.handler.handler`, timeout 15) and `${prefix}-trial-admin` (`shadow_trials.admin.handler`); REST API with resources `/uploads`, `/uploads/{examId}/complete`, `/exams/{examId}/label`, all `POST`, `api_key_required = true`, `AWS_PROXY` integration; deployment + stage `v1`; API key + usage plan (throttle vars) + key binding.
- Ingest role: `s3:PutObject` on `app-uploads/raw/*` and `app-uploads/labeled/*`, `s3:GetObject`/`HeadObject` on `app-uploads/raw/*`; `kms:GenerateDataKey`,`kms:Decrypt` on the key; DynamoDB `GetItem, PutItem, UpdateItem, Query, ConditionCheckItem` on both tables + GSI (TransactWriteItems is authorised per item action); `secretsmanager:GetSecretValue` on the token secret; logs.
- Admin role: `dynamodb:Query, UpdateItem` on trials table; logs.
- Outputs: `api_invoke_url` (ends with `/`), `api_key_id`, `api_key_value` (sensitive), `trial_admin_function_name`, `outcomes_table_name`, `trials_table_name`.
- Local env: thresholds 6/10/0.05, an `s3_endpoint_url` reachable from LocalStack Lambda containers (decide in Step 3; ledger it), reuse P2's local GitHub stub URL and secret.

- [ ] **Step 1: Failing check:** extend `tests/infra/` to assert local outputs include `api_invoke_url` and `trials_table_name` and `terraform validate` passes → FAIL.
- [ ] **Step 2:** Implement. **Step 3:** `make fmt && make check` → PASS; `make local-validate` → PASS. **Step 4: Commit** `feat: add ingest_api terraform module`

---

### Task 7: LocalStack end-to-end — upload, label, promote

**Files:**
- Create: `scripts/e2e-ingest-label.sh`; Modify: `Makefile` (`e2e-ingest-label`)
- Evidence: `docs/evidence/ingest-label-e2e.txt`

Script (uses API key from `terraform output -raw api_key_value`, never printed in evidence):
1. `POST uploads` for a synthetic lung exam with one small WAV generated on the fly (silence) → POST the file to the presigned target → `POST uploads/<id>/complete` → assert object + `metadata.json` + `_complete` in `app-uploads/raw/lung/<id>/`.
2. Six `POST exams/<id_k>/label` with `modelVersion "baseline-1"`, `shadowModelVersion "local-test"`, truth = shadow label ≠ current label → 6th response `decision: "promote"`; GitHub stub shows exactly one `model-promote` with `n=6`.
3. One more label → `counted:false`; stub still one record.
4. Request without `x-api-key` → 403.

- [ ] **Step 1:** `make e2e-ingest-label` → FAIL (target missing). **Step 2:** implement. **Step 3:** `make local-validate && make e2e-ingest-label` → PASS, evidence saved. **Step 4: Commit** `test: add localstack end-to-end check for ingest and label flow`

---

### Task 8: Docs and user steps

**Files:**
- Modify: `docs/plan.md` (Phase 5 ingest API → done locally; link P3), `README.md`
- Create: `docs/api/label-api.md` — the `POST exams/{examId}/label` wire contract (request/response/errors/limits, synthetic example) for P4 to code against
- Modify: `docs/model-release-runbook.md` (from P2) — append user steps

**USER STEPS (not executed by the agent):**
1. `terraform apply` in `environments/dev` (after P2's steps).
2. Read `api_invoke_url` and `api_key_value` (`terraform output -raw api_key_value`) and enter them in the app's Settings → Data sharing on test phones.
3. Decide real `n_min/n_max/p_max` in `terraform.tfvars` before a real trial.

- [ ] **Step 1:** Write docs. **Step 2:** `make check` → PASS. **Step 3: Commit** `docs: label API contract and runbook`
