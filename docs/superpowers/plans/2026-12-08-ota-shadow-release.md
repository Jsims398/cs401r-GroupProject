# OTA Shadow Release (AWS only) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship shadow models to phones over the air from S3, let an ML engineer promote or retire them from AWS, and email the engineer when a trial decides plus a daily status digest. No GitHub step anywhere.

**Architecture:** The model download Lambda (`model_dist`) gains a `shadow` slot backed by `models/<m>/shadow.json`. A new `model_admin` Lambda (invoked from the Lambda console or `aws lambda invoke`) does `publish_shadow`, `promote`, `retire`: it moves S3 pointers and closes trial rows. The label Lambda publishes to an SNS topic instead of sending a GitHub dispatch, and a scheduled `trial_digest` Lambda emails running-trial status daily.

**Tech Stack:** Python 3.12 Lambdas (boto3), moto + pytest, Terraform (`infrastructure/modules/ingest_api`), LocalStack 4 (S3, Lambda, API Gateway, DynamoDB, SNS, SQS, EventBridge), bash + AWS CLI v2, Android emulator + adb.

**Spec:** [2026-12-01-shadow-model-release-design.md](../specs/2026-12-01-shadow-model-release-design.md) plus its section 10 "Revision 2026-12-08" (added in Task 1). Phone contract: `cs401r-android-app/docs/api/model-distribution-api.md` (already built on app `main`).

## Global Constraints

- Branch: `feat/shadow-release-aws` in `cs401r-GroupProject`. No `git push`. No `terraform apply`/`destroy` or any mutating call against real AWS; LocalStack and moto only. Real-AWS steps are written as **USER STEP** and not run.
- Region `us-east-2`. Names built from `local.prefix` (`${var.project}-${var.environment}`); `make check-names` must pass.
- Pointer keys: `models/<modality>/current.json`, `models/<modality>/shadow.json`. Bundle: `models/<modality>/<version>/<bundle>`; record: `models/<modality>/<version>/publish.json`. Pointer fields exactly: `modality, version, publishedAt, specVersion, sizeBytes, sha256, bundle, files`.
- Manifest request body: `{}` or `{"slot":"current"}` → current; `{"slot":"shadow"}` → shadow. Every 200 has `"slot": "current"|"shadow"`. Shadow with no pointer → 404.
- Promote: write the shadow pointer as `current.json` with a **new `publishedAt` (now, epoch ms)**, then delete `shadow.json`. Retire: delete `shadow.json`. Phones compare only `publishedAt`.
- Trial pair key stays `"<currentVersion>#<shadowVersion>"`; trial status values `open | decided | promoted | retired | superseded`.
- Promotion is always a human action. Lambdas only notify.
- Decision rule unchanged (`shadow_trials/scoring.py`): `N_MIN`, `N_MAX`, `P_MAX` Terraform vars; local 6 / 10 / 0.05.
- Digest: daily, `cron(0 15 * * ? *)` (15:00 UTC), skipped when no trial is `open` or `decided`.
- Never log the API key, presigned URLs, or email addresses.

## Review Focus

1. **One shadow, many pairs.** Phones on the bundled model record `baseline-1#<shadow>`, phones on a downloaded current record `<ota-version>#<shadow>`. Promote/retire/supersede must close **every** row whose shadow half matches, not one pair. Test in Task 3.
2. **Promoting the wrong shadow.** The email names a version; if a newer shadow was published since, `promote` must refuse. `version` is required and must equal `shadow.json`'s. Test in Task 4.
3. **SNS subject limit.** SNS rejects subjects over 100 characters or containing newlines. Subjects are built short and truncated. Test in Task 5.
4. **Manual promote before the rule decides.** The engineer may promote/retire an `open` trial (their call). Rows in `open` or `decided` both close. Test in Task 3.
5. **Body edge cases on the manifest.** API Gateway sends `body: null` for an empty POST, and may send a non-object JSON. `null`/`""`/`{}` → current; non-object or bad JSON → 400, never 500. Test in Task 2.

---

### Task 1: Bring in the teammate's model API and record the redesign

**Files:**
- Merge: `origin/tychart-s3-infrastructure` and `origin/main` into `feat/shadow-release-aws`
- Modify: `docs/superpowers/specs/2026-12-01-shadow-model-release-design.md` (append section 10)
- Modify: `docs/superpowers/plans/2026-12-01-shadow-model-release-overview.md` (P5 row)

**Interfaces:**
- Produces: `services/model_dist/handler.py` (`Deps`, `handler`, `latest`), `scripts/publish-model.sh`, `tests/services/test_model_dist.py` on this branch.

- [ ] **Step 1:** `git fetch origin` then `git merge --no-ff origin/tychart-s3-infrastructure`, then `git merge --no-ff origin/main`. Resolve conflicts keeping both sides (expected only in `README.md`, `.gitignore`, `tests/infra/test_terraform_envs.py`).
- [ ] **Step 2:** Run `make test`. Expected: all pass (moto only).
- [ ] **Step 3:** Run `make validate check-names`. Expected: `Success!` per env and `OK: no hardcoded names`.
- [ ] **Step 4:** Append to the spec a section `## 10. Revision 2026-12-08 (user decisions)` with these bullets: GitHub PR/workflow path dropped, AWS only; shadow delivered OTA via `models/<m>/shadow.json`; ML engineer runs `publish_shadow` / `promote` / `retire` on the `model_admin` Lambda from the console or CLI (SageMaker approval buttons maybe later); trial decision emails via SNS instead of `repository_dispatch`; daily digest email; promotion stays manual; sections 5.1 delivery, 5.6 and `model_release` dispatch are superseded. In the overview, set P5 to "Replaced by [2026-12-08-ota-shadow-release.md](2026-12-08-ota-shadow-release.md)".
- [ ] **Step 5:** Commit: `git commit -m "docs: record AWS-only OTA shadow release decision"` (merge commits already made in Step 1).

---

### Task 2: Shadow slot in the manifest Lambda

**Files:**
- Modify: `services/model_dist/handler.py`
- Test: `tests/services/test_model_dist.py`

**Interfaces:**
- Produces: `latest(modality: str | None, deps: Deps, slot: str = "current") -> dict` (response gains `"slot"`); `SLOTS = ("current", "shadow")`; module-level `pointer_key(modality: str, slot: str) -> str` returning `models/<m>/<slot>.json` (Task 4 imports it).

- [ ] **Step 1: Write failing tests** (extend `publish()` helper with `slot="current"` arg writing `<slot>.json`; `event()` gains `body=None`):

```python
def test_empty_body_serves_current_with_slot(deps):
    publish(deps, pointer())
    for b in (None, "", "{}", '{"slot":"current"}'):
        r = body(handler(event(body=b), None, deps))
        assert r["slot"] == "current" and r["version"] == VERSION

def test_shadow_slot_reads_shadow_pointer(deps):
    publish(deps, pointer())
    publish(deps, pointer(version="2026-12-08", publishedAt=1796500000000), slot="shadow")
    r = body(handler(event(body='{"slot":"shadow"}'), None, deps))
    assert r["slot"] == "shadow" and r["version"] == "2026-12-08"
    assert "models/heart/2026-12-08/" in r["url"]

def test_no_shadow_running_is_404(deps):
    publish(deps, pointer())
    r = handler(event(body='{"slot":"shadow"}'), None, deps)
    assert r["statusCode"] == 404 and "no shadow model" in body(r)["error"]

@pytest.mark.parametrize("b", ['{"slot":"canary"}', "[1]", "not json", '{"slot":5}'])
def test_bad_body_is_400(deps, b):
    publish(deps, pointer())
    assert handler(event(body=b), None, deps)["statusCode"] == 400
```

- [ ] **Step 2:** `.venv/Scripts/python.exe -m pytest tests/services/test_model_dist.py -v` → new tests FAIL (`KeyError: 'slot'` / 200 instead of 404/400).
- [ ] **Step 3:** Implement `_slot(event) -> str` (raises `BadRequest("slot must be one of ['current', 'shadow']")` or `BadRequest("body must be a JSON object")`), pass it to `latest`, use `pointer_key`, 404 message `no current model published for <m>` / `no shadow model running for <m>`, error messages in `_pointer` name the real key. Update the module docstring (both slots; contract link).
- [ ] **Step 4:** Same pytest command → all PASS (old tests unchanged).
- [ ] **Step 5:** Commit `feat: serve shadow slot from model distribution API`.

---

### Task 3: Close trial rows by shadow version

**Files:**
- Modify: `services/shadow_trials/admin.py`
- Test: `tests/services/test_trial_admin.py`

**Interfaces:**
- Produces (Task 4 calls these with a DynamoDB `Table`):
  - `close_shadow_trials(table, modality: str, shadow_version: str, final: str) -> list[str]` — every row of `modality` whose pair ends `#<shadow_version>` and status in `("open", "decided")` → `final` (`"promoted"` | `"retired"`); returns changed pairs.
  - `supersede_other_shadows(table, modality: str, keep_shadow_version: str) -> list[str]` — rows in `open`/`decided` whose shadow half ≠ `keep_shadow_version` → `superseded`.
- Existing `handler` keeps working (unused by new code; leave it).

- [ ] **Step 1: Failing tests** (reuse the file's existing moto table fixture):

```python
def test_promote_closes_every_pair_for_that_shadow(table):
    put_rows(table, "heart", {"baseline-1#2026-12-08": "open", "2026-12-04#2026-12-08": "decided",
                              "baseline-1#2026-11-30": "superseded"})
    changed = close_shadow_trials(table, "heart", "2026-12-08", "promoted")
    assert sorted(changed) == ["2026-12-04#2026-12-08", "baseline-1#2026-12-08"]
    assert status(table, "heart", "baseline-1#2026-11-30") == "superseded"

def test_close_ignores_other_modalities_and_final_rows(table):
    put_rows(table, "lung", {"baseline-1#2026-12-08": "open"})
    put_rows(table, "heart", {"baseline-1#2026-12-08": "retired"})
    assert close_shadow_trials(table, "heart", "2026-12-08", "promoted") == []

def test_supersede_keeps_new_shadow_rows(table):
    put_rows(table, "heart", {"baseline-1#old": "open", "baseline-1#new": "open"})
    assert supersede_other_shadows(table, "heart", "new") == ["baseline-1#old"]

def test_close_rejects_unknown_final(table):
    with pytest.raises(ValueError):
        close_shadow_trials(table, "heart", "v", "open")
```

- [ ] **Step 2:** `pytest tests/services/test_trial_admin.py -v` → FAIL (ImportError).
- [ ] **Step 3:** Implement both on top of the existing `_rows` paging and a conditional update `#s IN (:open, :decided)` (swallow `ConditionalCheckFailedException`, as `_supersede` does). Pair split with `pair.split("#", 1)[1]`.
- [ ] **Step 4:** Same command → PASS.
- [ ] **Step 5:** Commit `feat: close shadow trials by shadow version`.

---

### Task 4: `model_admin` Lambda (publish_shadow / promote / retire)

**Files:**
- Create: `services/model_admin/__init__.py`, `services/model_admin/handler.py`
- Test: `tests/services/test_model_admin.py`

**Interfaces:**
- Consumes: `model_dist.handler.pointer_key`, `SLOTS`; `shadow_trials.admin.close_shadow_trials`, `supersede_other_shadows`; `shadow_trials.labels.MODALITIES`.
- Produces:
  - `@dataclass Deps: s3, bucket: str, trials: Any (DynamoDB Table), now_ms: Callable[[], int]`; `default_deps()` from env `ARTIFACTS_BUCKET`, `TRIALS_TABLE`, optional `S3_ENDPOINT_URL`.
  - `handler(event: dict, context, deps: Deps | None = None) -> dict`. Event: `{"action": "publish_shadow"|"promote"|"retire", "modality": str, "version": str}` — `version` required for all three.
  - Return: `{"ok": True, "action", "modality", "version", "publishedAt": int|None, "trials": list[str]}`.
  - Errors raise `ValueError` with a plain message (Lambda console shows it); nothing is changed when an error is raised before the first write.

Behaviour:
- `publish_shadow`: read `models/<m>/<version>/publish.json` (missing → `ValueError("<m> <version> is not published; run publish-model.sh first")`). If `current.json` exists and its `specVersion` ≠ the record's → `ValueError("specVersion mismatch ...")`. Write `shadow.json` = pointer built from the record (same fields as `write_pointer` in `publish-model.sh`) with `publishedAt = now_ms()`. Then `supersede_other_shadows(..., version)`.
- `promote`: `shadow.json` missing → `ValueError("no shadow running for <m>")`; its `version` ≠ event `version` → `ValueError("shadow is <x>, not <version>; nothing changed")`. Write it as `current.json` with new `publishedAt`, then delete `shadow.json`, then `close_shadow_trials(..., "promoted")`.
- `retire`: same two checks; delete `shadow.json`; `close_shadow_trials(..., "retired")`.
- Logs one JSON line `{"action","modality","version","trials"}`.

- [ ] **Step 1: Failing tests** (moto S3 bucket + trials table; `now_ms=lambda: 1796600000000`; helper `seed_publish(deps, m, v, spec="2.0")` writes `publish.json`):

```python
def test_publish_shadow_writes_pointer_and_supersedes(deps):
    seed_publish(deps, "heart", "2026-12-08"); put_rows(deps.trials, "heart", {"baseline-1#old": "open"})
    r = handler(ev("publish_shadow", "2026-12-08"), None, deps)
    p = read_json(deps, "models/heart/shadow.json")
    assert p["version"] == "2026-12-08" and p["publishedAt"] == 1796600000000
    assert r["trials"] == ["baseline-1#old"]

def test_publish_shadow_unknown_version_changes_nothing(deps):
    with pytest.raises(ValueError, match="not published"):
        handler(ev("publish_shadow", "2099-01-01"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")

def test_publish_shadow_spec_mismatch_refused(deps):
    seed_current(deps, "heart", spec="2.0"); seed_publish(deps, "heart", "2026-12-08", spec="3.0")
    with pytest.raises(ValueError, match="specVersion"):
        handler(ev("publish_shadow", "2026-12-08"), None, deps)

def test_promote_moves_shadow_to_current_with_new_published_at(deps):
    seed_shadow(deps, "heart", "2026-12-08", published=1796500000000)
    put_rows(deps.trials, "heart", {"baseline-1#2026-12-08": "decided", "2026-12-04#2026-12-08": "open"})
    r = handler(ev("promote", "2026-12-08"), None, deps)
    cur = read_json(deps, "models/heart/current.json")
    assert cur["version"] == "2026-12-08" and cur["publishedAt"] == 1796600000000
    assert not exists(deps, "models/heart/shadow.json")
    assert len(r["trials"]) == 2

def test_promote_wrong_version_refused_and_nothing_changes(deps):
    seed_shadow(deps, "heart", "2026-12-09")
    with pytest.raises(ValueError, match="nothing changed"):
        handler(ev("promote", "2026-12-08"), None, deps)
    assert exists(deps, "models/heart/shadow.json")

def test_retire_deletes_shadow_and_marks_retired(deps):
    seed_shadow(deps, "heart", "2026-12-08"); put_rows(deps.trials, "heart", {"baseline-1#2026-12-08": "open"})
    handler(ev("retire", "2026-12-08"), None, deps)
    assert not exists(deps, "models/heart/shadow.json")
    assert status(deps.trials, "heart", "baseline-1#2026-12-08") == "retired"

@pytest.mark.parametrize("e", [{"action": "nuke", "modality": "heart", "version": "v"},
                               {"action": "promote", "modality": "spleen", "version": "v"},
                               {"action": "promote", "modality": "heart"}])
def test_bad_events_rejected(deps, e):
    with pytest.raises(ValueError):
        handler(e, None, deps)
```

- [ ] **Step 2:** `pytest tests/services/test_model_admin.py -v` → FAIL (ModuleNotFoundError).
- [ ] **Step 3:** Implement per Interfaces/Behaviour. Share trial-table test helpers by moving `put_rows`/`status` into `tests/services/conftest.py`.
- [ ] **Step 4:** `make test` → all PASS.
- [ ] **Step 5:** Commit `feat: add model admin Lambda for shadow publish, promote and retire`.

---

### Task 5: Decision alerts via SNS instead of GitHub

**Files:**
- Create: `services/shadow_trials/report.py`, `services/common/notify.py`
- Modify: `services/ingest/labels.py`, `services/ingest/handler.py`
- Test: `tests/services/test_report.py`, modify `tests/services/test_label_flow.py`, `tests/services/test_label_hardening.py`

**Interfaces:**
- Consumes: `store.try_decide(...)` payload (keys `modality, current_version, shadow_version, n, both_right, only_current_right, only_shadow_right, both_wrong, p_value, by_source, by_reviewer`) plus `decided["decision"]` (`"promote"|"retire"`).
- Produces:
  - `report.decision_message(decision: str, payload: dict, admin_function: str) -> tuple[str, str]` — subject e.g. `[AI for Life] heart shadow 2026-12-08: ready to promote` / `...: should retire`; body: the four counts, n, p-value (4 decimals), by_source and by_reviewer tables, and the exact command `aws lambda invoke --function-name <admin_function> --cli-binary-format raw-in-base64-out --payload '{"action":"promote","modality":"heart","version":"2026-12-08"}' out.json` (retire command shown too). Includes a line saying nothing changes until a person runs it.
  - `report.subject_safe(s: str) -> str` — strips newlines, truncates to 100 chars.
  - `notify.publish_alert(sns, topic_arn: str, subject: str, message: str) -> None` (calls `sns.publish`, subject passed through `subject_safe`).
  - `LabelSettings` drops `github_repo, token_secret_arn, github_api_url`; adds `alert_topic_arn: str` (env `ALERT_TOPIC_ARN`) and `model_admin_function: str` (env `MODEL_ADMIN_FUNCTION`).
  - `ingest.handler.Deps` drops `dispatch`, `get_token`; adds `notify: Callable[[str, str, str], None]` (topic, subject, message); `default_deps()` binds it to an SNS client.
- Keep `store.try_decide / reopen / mark_dispatched` and the fire-once logic as is: notify failure → `reopen` + re-raise; success → `mark_dispatched`.

- [ ] **Step 1: Failing tests.** In `test_report.py` (`PAYLOAD` is a literal dict in the try_decide shape with `only_shadow_right: 7` and `p_value: 0.0352`; the message formats the payload's `p_value`, it does not recompute it):

```python
def test_promote_message_has_counts_pvalue_and_command():
    subject, body = decision_message("promote", PAYLOAD, "ai-for-life-local-model-admin")
    assert subject == "[AI for Life] heart shadow 2026-12-08: ready to promote"
    assert "only shadow right: 7" in body and "p = 0.0352" in body
    assert '"action":"promote","modality":"heart","version":"2026-12-08"' in body

def test_subject_safe_truncates_and_strips_newlines():
    assert subject_safe("a\nb" + "x" * 200) == ("a b" + "x" * 200)[:100]
```

In the label-flow tests, replace the fake `dispatch` with a recording `notify` and assert one call with subject containing `ready to promote` after the deciding label, zero calls on later labels, and `reopen` behaviour when `notify` raises (mirror the existing dispatch-failure test).
- [ ] **Step 2:** `pytest tests/services -v` → FAIL.
- [ ] **Step 3:** Implement. Update `labels.py` module docstring ("emails the ML engineer via SNS").
- [ ] **Step 4:** `make test` → PASS. `grep -rn "send_dispatch\|GITHUB" services/ingest` → no matches.
- [ ] **Step 5:** Commit `feat: email trial decisions via SNS instead of GitHub dispatch`.

---

### Task 6: Daily trial digest Lambda

**Files:**
- Create: `services/shadow_trials/digest.py`
- Modify: `services/shadow_trials/report.py`
- Test: `tests/services/test_digest.py`

**Interfaces:**
- Consumes: `report.subject_safe`, `notify.publish_alert`, `scoring.mcnemar_exact_p`, `scoring.Rule`, `admin._rows`.
- Produces:
  - `report.digest_message(rows: list[dict], rule: Rule, admin_function: str) -> tuple[str, str] | None` — `None` when no row is `open`/`decided`. Subject `[AI for Life] shadow trials daily: <k> running`. One block per row: modality, pair, status, `n/N_MIN`, four counts, p-value, and "decision email sent" when `decided`.
  - `digest.handler(event, context, deps=None) -> {"sent": bool, "trials": int}`; `Deps(trials, notify, topic_arn, rule, admin_function)`; env `TRIALS_TABLE, ALERT_TOPIC_ARN, MODEL_ADMIN_FUNCTION, N_MIN, N_MAX, P_MAX`. Queries the four modalities.

- [ ] **Step 1: Failing tests:**

```python
def test_digest_lists_running_trials_only(deps):
    put_rows(deps.trials, "heart", {"baseline-1#2026-12-08": "open", "baseline-1#old": "retired"},
             counts={"only_shadow_right": 7, "only_current_right": 3, "both_right": 13})
    r = handler({}, None, deps)
    assert r == {"sent": True, "trials": 1}
    subject, body = deps.sent[0]
    assert subject == "[AI for Life] shadow trials daily: 1 running"
    assert "heart" in body and "23/6" in body and "baseline-1#old" not in body

def test_no_running_trials_sends_nothing(deps):
    assert handler({}, None, deps) == {"sent": False, "trials": 0} and deps.sent == []
```

- [ ] **Step 2:** `pytest tests/services/test_digest.py -v` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `make test` → PASS.
- [ ] **Step 5:** Commit `feat: daily shadow trial digest email`.

---

### Task 7: Merge Joey's retrain pipeline and publish approved models as shadows

*Added 2026-12-09 (user decision: a newly trained, Approved model starts a new shadow trial, not a direct replacement of current).*

**Files:**
- Merge: `origin/sagemaker-joey` into `feat/shadow-release-aws` (conflicts expected only in `.gitignore`, `README.md`: keep both sides)
- Modify: `services/retrain/publish.py`, `tests/services/test_retrain_publish.py` (+ `tests/services/retrain_fakes.py` if a fake Lambda client is needed)
- Modify: `infrastructure/modules/retrain/{main.tf,variables.tf}`, `infrastructure/environments/dev-retrain/{main.tf,variables.tf,terraform.tfvars.example}`
- Modify: `docs/retrain-runbook.md` (shadow mode section)

**Interfaces:**
- Consumes: `model_admin` Lambda event `{"action":"publish_shadow","modality":m,"version":v}` and its return `{"ok":True,...,"trials":[...]}` (Task 4); `shadow_trials.report._command` for the promote/retire command lines (Task 5).
- Produces: `PUBLISH_MODE` values `shadow | pointer | stage | off` (`MODES` in publish.py); `Deps` gains `lam` (boto3 Lambda client) and `admin_function: str` (env `MODEL_ADMIN_FUNCTION`). Terraform var `publish_mode` default **`"shadow"`**; new var `model_admin_function_name` (default `"${project}-${environment}-model-admin"`, built in the env, not hardcoded in the module).

Behaviour of `PUBLISH_MODE=shadow`:
- Same checks, bundle, `publish.json`, lock and package metadata as `stage` (no `current.json` write).
- Then invoke `admin_function` synchronously (`InvocationType="RequestResponse"`) with `publish_shadow` for the new version. A `FunctionError` in the response, or `ok` not true → raise (the existing `except Exception` path emails "publish FAILED" and the lock is released by the existing cleanup).
- Email subject `DxAI shadow trial started: <m> <version>`; body names the replaced shadow trials (`trials` from the admin result), and the promote and retire commands.
- `update_model_package` metadata `published_mode` = `"shadow"`.
- Return `{"published": False, "staged": True, "shadow": True, "version", "package_version", "replaced_version"}`.

IAM (module `retrain`, publish role): add `lambda:InvokeFunction` on `arn:aws:lambda:<region>:<account>:function:<model_admin_function_name>` (build ARN from `data.aws_region` / `data.aws_caller_identity`). Env var `MODEL_ADMIN_FUNCTION`. Variable validation accepts `shadow`.

- [ ] **Step 1:** `git merge --no-ff origin/sagemaker-joey`; resolve the two text conflicts keeping both sides; `make test` → all pass (ours + Joey's).
- [ ] **Step 2: Failing tests** in `test_retrain_publish.py` (follow the file's existing fakes):

```python
def test_shadow_mode_stages_bundle_and_calls_publish_shadow(...):
    # Approved package, PUBLISH_MODE=shadow, admin fake returns {"ok": True, "trials": ["baseline-1#old"]}
    # asserts: publish.json written; current.json NOT written; admin invoked once with
    #   {"action":"publish_shadow","modality":<m>,"version":<new version>}; result["shadow"] is True;
    #   email subject == f"DxAI shadow trial started: {m} {version}"; body contains '"action":"promote"'.

def test_shadow_mode_admin_error_raises_and_emails_failure(...):
    # admin fake returns FunctionError → handler raises; subject "DxAI model publish FAILED"; lock key deleted.

def test_publish_mode_shadow_is_accepted_by_default_deps(monkeypatch): ...
```

- [ ] **Step 3:** `pytest tests/services/test_retrain_publish.py -v` → new tests FAIL.
- [ ] **Step 4:** Implement publish.py + Terraform. Update the module docstring (modes list) and `docs/retrain-runbook.md`.
- [ ] **Step 5:** `make test` and `make fmt validate check-names` → PASS (validate covers `dev-retrain`).
- [ ] **Step 6:** Commit `feat: publish approved models as shadow trials`.
- **USER STEP (real AWS, later):** apply `environments/dev` (creates `model-admin`) **before** applying `environments/dev-retrain` with `publish_mode = "shadow"`. (SUPERSEDED by the ruling: apply dev-retrain first, then dev; see docs/model-shadow-ops.md section 1.) Tell Joey publish.py and his module changed.

---

### Task 8: Terraform + LocalStack wiring

**Files:**
- Modify: `infrastructure/modules/ingest_api/{main.tf,variables.tf,outputs.tf}`
- Modify: `infrastructure/environments/{local,dev}/{main.tf,outputs.tf}`
- Modify: `docker-compose.yml` (`SERVICES` += `sns,sqs`)
- Test: `tests/infra/test_terraform_envs.py`

**Interfaces:**
- Produces outputs (both envs): `alert_topic_arn`, `model_admin_function_name`, `trial_digest_function_name` (existing `rest_api_id`, `api_key_value`, `artifacts_bucket_name` unchanged).
- Module variables: `alert_topic_arn` (string, required), `digest_schedule` (default `"cron(0 15 * * ? *)"`). Remove `github_repo`, `github_token_secret_arn`, `github_api_url` from `ingest_api` (the `model_release` module keeps its own).

Alert topic (one topic for everything, Joey's `${prefix}-ml-alerts`; amended 2026-12-09):
- dev env: `data "aws_sns_topic" "alerts" { name = "${var.project}-${var.environment}-ml-alerts" }` (created and subscribed by `environments/dev-retrain`; apply that first) → pass its ARN as `alert_topic_arn`. No new topic, no email subscriptions here.
- local env (no retrain module; LocalStack has no SageMaker): `resource "aws_sns_topic" "alerts"` named `${prefix}-ml-alerts` → pass its ARN. Output `alert_topic_arn` from both envs.

Resources (all names from `local.prefix`):
- Label Lambda: env `ALERT_TOPIC_ARN`, `MODEL_ADMIN_FUNCTION`; IAM `sns:Publish` on the topic; remove Secrets Manager read.
- `model_admin` Lambda `${prefix}-model-admin`, handler `model_admin.handler.handler`, same services zip, timeout 30; role: `s3:GetObject,PutObject,DeleteObject` on `${artifacts}/models/*`, `s3:ListBucket` with `s3:prefix models/*`, `dynamodb:Query,UpdateItem` on trials table, KMS `Decrypt,GenerateDataKey`. **No API Gateway route.**
- `trial_digest` Lambda `${prefix}-trial-digest`; role: `dynamodb:Query` on trials, `sns:Publish`; `aws_cloudwatch_event_rule` with `schedule_expression = var.digest_schedule` + target + `aws_lambda_permission`.
- `model_dist` + ingest presign endpoint: local env sets `s3_endpoint_url = "https://s3.localhost.localstack.cloud:4566"` (phone rejects `http://` manifest URLs).
- Local env: delete the `github_trial_admin` policy block only if `model_release` no longer exports what it needs; otherwise leave it.
- Engineer emails stay on Joey's topic (`alert_emails` in `environments/dev-retrain`); nothing to add in `dev`.

- [ ] **Step 1:** Add to `test_terraform_envs.py` assertions that both envs' `outputs.tf` define the three outputs and that `modules/ingest_api/main.tf` contains no `GITHUB_`. Run `pytest tests/infra -v` → FAIL.
- [ ] **Step 2:** Implement the Terraform.
- [ ] **Step 3:** `make fmt validate check-names test` → PASS.
- [ ] **Step 4:** `docker compose up -d --wait` (recreates LocalStack with sns/sqs), then `make local-validate`. Expected: apply completes; `awslocal sns list-topics` shows `ai-for-life-local-ml-alerts`; `awslocal lambda list-functions` shows `-model-admin` and `-trial-digest`.
- [ ] **Step 5:** HTTPS check from the host (no `-k`): `curl -s https://s3.localhost.localstack.cloud:4566/_localstack/health` → JSON. If the cert is untrusted, stop and report (LocalStack could not fetch its cert; fix by giving the container internet access).
- [ ] **Step 6:** Commit `feat: wire model admin, alerts topic and daily digest in Terraform`.

---

### Task 9: `publish-model.sh` slots + engineer runbook

**Files:**
- Modify: `scripts/publish-model.sh`
- Create: `docs/model-shadow-ops.md`
- Modify: `docs/model-distribution-handoff.md` (§12 Q3 answered: shadow slot done; point at the runbook)

**Interfaces:**
- Consumes: `model_admin` event shape (Task 4); output `model_admin_function_name` (Task 8).
- CLI:
  - `publish-model.sh [--slot shadow] <modality> <src> [version]` — uploads bundle + `publish.json` as today; `--slot current` (default) writes `current.json` as today; `--slot shadow` then invokes `model_admin` `publish_shadow`.
  - `publish-model.sh --promote <modality> <version>` and `--retire <modality> <version>` — invoke `model_admin`, print its JSON result; non-`ok` or `FunctionError` → exit 1.
  - `ADMIN_FUNCTION` env var overrides the Terraform output lookup. `AWS_ENDPOINT_URL` (AWS CLI v2 native) points every call at LocalStack.

- [ ] **Step 1:** Implement with `aws lambda invoke --cli-binary-format raw-in-base64-out --payload "$JSON" "$WORK/out.json"`; fail when the response has `"FunctionError"` and print the error message from `out.json`.
- [ ] **Step 2:** Verify on LocalStack (needs Task 8 applied), from repo root with `AWS_ENDPOINT_URL=https://localhost.localstack.cloud:4566 ENV_DIR=infrastructure/environments/local`:
  - `scripts/publish-model.sh skin ../cs401r-android-app/app/src/main/assets/models/skin/current 2026-12-07` → `published skin 2026-12-07`.
  - `scripts/publish-model.sh --slot shadow skin <same dir> 2026-12-08` → result JSON `"ok": true`; `awslocal s3 cp s3://<artifacts>/models/skin/shadow.json -` shows version `2026-12-08`.
  - `--promote skin 2026-12-09` → exit 1 with `shadow is 2026-12-08, not 2026-12-09; nothing changed`.
- [ ] **Step 3:** Write `docs/model-shadow-ops.md` for the ML engineer: what the two emails mean; how to read counts and p-value; the three commands (script and raw `aws lambda invoke` / Lambda console "Test" event JSON); rollback = `publish-model.sh --rollback`; what phones do after each action (from the app contract: promote reuses files, retire/promote clears the phone's shadow on its next daily check).
- [ ] **Step 4:** Commit `feat: publish, promote and retire shadow models from publish-model.sh`.

---

### Task 10: Server end-to-end on LocalStack

**Files:**
- Create: `scripts/e2e-shadow-ota.sh`, `tests/e2e/shadow_ota_e2e.py`
- Modify: `Makefile` (target `e2e-shadow-ota`), `scripts/e2e-ingest-label.sh` + `tests/e2e/ingest_label_e2e.py` (assert an SNS message via SQS instead of the GitHub stub)
- Evidence: `docs/evidence/shadow-ota-e2e.txt`

**Interfaces:**
- Consumes: Task 8 outputs; Task 9 script; label body shape from `docs/api/label-api.md`.
- Test subscription: the script creates SQS queue `e2e-alerts`, subscribes it to `alert_topic_arn` (raw delivery off), and the Python reads messages from it.

Script flow (each line prints PASS/FAIL; exit non-zero on first FAIL):
1. Publish skin current `2026-12-07` and shadow `2026-12-08` (Task 9 commands).
2. `POST https://<api>.execute-api.localhost.localstack.cloud:4566/v1/models/skin/latest` with `{}` and `{"slot":"shadow"}`: both 200, `slot` matches, `url` starts `https://`; download each URL with no API key; size and sha256 match.
3. Post 6 labels for pair `2026-12-07#2026-12-08` where shadow right / current wrong on all 6 (n_min 6 → p = 0.03125 < 0.05) → last response `decision: "promote"`; SQS gets exactly one message, subject `[AI for Life] skin shadow 2026-12-08: ready to promote`.
4. Invoke `trial-digest` directly → SQS message `shadow trials daily: 1 running`.
5. `--promote skin 2026-12-08` → manifest current now `2026-12-08` with a larger `publishedAt` and the same `sha256` as the shadow was; shadow → 404; trial row `promoted`.
6. Publish shadow `2026-12-09`, `--retire skin 2026-12-09` → shadow 404, row `retired`.

- [ ] **Step 1:** Write the script + Python (reuse `ingest_label_e2e.py` helpers for API key and label posting).
- [ ] **Step 2:** `make e2e-shadow-ota` → all PASS; evidence saved.
- [ ] **Step 3:** Update the ingest-label e2e to read SQS; `make e2e-ingest-label` → PASS.
- [ ] **Step 4:** Commit `test: LocalStack end-to-end for OTA shadow release` (include evidence file).

---

### Task 11: Phone end-to-end on the emulator (LocalStack)

**Files:**
- Create: `docs/evidence/shadow-ota-phone.md` (results, log excerpts, screenshots in `docs/evidence/img/`)

No code. Uses app `main` (414049b or later) built with Android Studio's JDK (`JAVA_HOME="C:/Program Files/Android/Android Studio/jbr"`). Skin is used because the emulator's virtual camera can take a non-sample photo (sample exams cannot be labeled).

- [ ] **Step 1:** LocalStack state: re-run Task 10 step 1 only (fresh skin current `2026-12-07` + shadow `2026-12-08`; bump versions if they exist).
- [ ] **Step 2:** Start the emulator, `adb reverse tcp:4566 tcp:4566`. DNS check: `adb shell ping -c1 s3.localhost.localstack.cloud` resolves to `127.0.0.1`. If not, stop and report (fallback to decide with user: emulator `-dns-server 8.8.8.8`).
- [ ] **Step 3:** Install the debug app. Settings: API URL `https://<rest_api_id>.execute-api.localhost.localstack.cloud:4566/v1/`, API key from `terraform output -raw api_key_value`. Tap "Check for model updates".
- [ ] **Step 4:** `adb logcat -s DxAI/ModelUpdate DxAI/Model` shows skin current and shadow installed; `adb shell run-as com.aiforlife.app ls files/models-ota/skin/` lists `2026-12-07`, `2026-12-08`, `current.json`, `shadow.json`.
- [ ] **Step 5:** Run a skin exam with the virtual camera. In the exam DB (`run-as ... sqlite3` or Past Result) the row has `modelVersion = 2026-12-07`, `shadowModelVersion = 2026-12-08`.
- [ ] **Step 6:** Clinician mode → Review exams → label it (sharing on). `awslocal dynamodb scan --table-name <trials>` shows row `skin / 2026-12-07#2026-12-08` with `n = 1`.
- [ ] **Step 7:** `--promote skin 2026-12-08`, tap Check again: log shows current = `2026-12-08` with no download (same sha256 reused) and shadow pointer cleared; `shadow.json` gone on device.
- [ ] **Step 8:** Publish shadow `2026-12-10`, Check (installs), `--retire skin 2026-12-10`, Check → shadow cleared.
- [ ] **Step 9:** Write `docs/evidence/shadow-ota-phone.md`; commit `docs: phone end-to-end evidence for OTA shadow release`.

**USER STEPS (real AWS, not run here):** (apply order superseded: dev-retrain first, then dev, see docs/model-shadow-ops.md section 1) `terraform apply` in `environments/dev`, then in `environments/dev-retrain` with `publish_mode = "shadow"` and `alert_emails` set; confirm the SNS subscription email; publish a real shadow with `publish-model.sh --slot shadow`; tell the teammate their `model_dist` code now has slots (their branch should rebase on this one).
