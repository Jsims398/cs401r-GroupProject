# End-to-end ML pipeline test

The full loop, from a phone upload to the phone running a retrained model:

```
upload → complete → label → retrain trigger → snapshot → SageMaker pipeline (Prepare, Train,
Evaluate + gate, Register) → registry (PendingManualApproval) → approval → publish Lambda →
shadow trial (model-admin) → POST models/{m}/latest serves it → phone downloads it → promote → current
```

No single environment can run all of it. LocalStack Community has no SageMaker, and on real AWS
some steps write training data or start a real shadow trial. So each stage is proven where it
is safe, and the stages are joined by the data each one hands to the next. This page lists where
each stage is proven, the commands, and the steps that only a person may run (**USER STEP**).

## Stage map

| # | Stage | Where it is proven | Evidence |
|---|---|---|---|
| 1 | `POST uploads` → presigned POST → `complete` | unit tests; LocalStack `make e2e-ingest-label`; contract test against the real handlers (stub); **dev: `scripts/verify-api.sh`** (USER STEP 1) | `ingest-label-e2e.txt`, `api-contract-stub.txt`, `api-contract-dev-<date>.txt` |
| 2 | `POST exams/{id}/label` → `label.json` + trial tally → promote/retire decision | unit tests (`test_label_flow.py`); LocalStack `make e2e-ingest-label` (runs until a promote dispatch) | `ingest-label-e2e.txt` |
| 3 | Retrain trigger counts usable labels, snapshots them, starts the pipeline | unit tests with moto (`test_retrain_trigger.py`, `test_retrain_feedback.py`); dev: the hourly trigger runs and reports `wait` (Loki `service="retrain-trigger"`) | Loki; `ml-loop-status-2026-12-14.md` §1 |
| 4 | Pipeline: Prepare → Train → Evaluate (gate) → Register | **real AWS only** (SageMaker). Full runs on 2026-12-10/11 for all four modalities | `ml-loop-status-2026-12-14.md`, `ml-gate-2026-12-11.md` |
| 5 | Gate blocks a candidate that is not shown to be better | real AWS: lung, ear and skin blocked at Register; unit tests (`test_gate_contracts.py`, `test_metrics_gate.py`, `test_register.py`) | `ml-gate-2026-12-11.md` |
| 6 | Registry: passed candidate is `PendingManualApproval` | real AWS: heart v2 | `ml-loop-status-2026-12-14.md` §4 |
| 7 | Approval → publish Lambda (shadow mode) → model-admin `publish_shadow` → `models/<m>/shadow.json` | unit tests (`test_retrain_publish.py`, `test_model_admin.py`); LocalStack `make e2e-shadow-ota`; **dev: approve heart v2** (USER STEP 3) | `shadow-ota-e2e.txt`; this run |
| 8 | `POST models/{m}/latest {"slot":"shadow"}` serves the new version | `verify-api.sh` §2; `e2e-ml-status.sh <m> <base> <key>` §6 | this run |
| 9 | Phone downloads and runs both models | emulator against LocalStack and against dev | `shadow-ota-phone.md`, `shadow-ota-live-aws.md`; this run (USER STEP 4) |
| 10 | Trial decides → promote → `current.json` | LocalStack `make e2e-shadow-ota`; dev (2026-12-10) | `shadow-ota-live-aws.md` |

What is **not** run on dev on purpose: stage 3 with synthetic data. Starting a run from app labels
needs 20 *complete* labelled exams of one modality (input file + `_complete` + `label.json`), and
the snapshot it writes is immutable training data that is never deleted. Synthetic exams would end
up in the next real training set. Stage 3 is covered by the moto tests and by the trigger's hourly
`wait` decisions in Loki. Stage 4 is started by hand instead (`ml/pipeline/pipeline.py start`).

## Read-only status at any time

```bash
AWS_PROFILE=401rgroup bash scripts/e2e-ml-status.sh heart            # stages 3-7
AWS_PROFILE=401rgroup bash scripts/e2e-ml-status.sh heart "$BASE" "$KEY"   # + stage 8
```

It lists snapshots, the latest executions with step failure reasons, the gate checks from
`evaluation.json`, the registry, the published pointers and what the API serves. It changes nothing.

## Watch it in Grafana (Explore, Loki `grafanacloud-logs`)

| What | LogQL |
|---|---|
| Pipeline, step, training and processing job state changes | `{env="dev", service="ml-events"} \| json \| source="aws.sagemaker"` |
| Only failures | `{env="dev", service="ml-events"} \|~ "\"(currentStepStatus\|currentPipelineExecutionStatus\|TrainingJobStatus\|ProcessingJobStatus)\":\"Failed\""` |
| Hourly retrain decision per modality | `{env="dev", service="retrain-trigger", kind="app"}` |
| Publish on approval (shipped after the next `dev` apply) | `{env="dev", service="model-publish"}` |
| Shadow trial started / promote / retire | `{env="dev", service="model-admin"}` |
| Phones fetching the shadow | `{env="dev", service="api-gateway"} \| json \| resourcePath="/models/{modality}/latest"` |

The alert rule "SageMaker / Glue job failed" emails on any failed step ([alerts.md](alerts.md)).

## USER STEPS for a full run on dev

Run them in order; each one is a real change to AWS. `aws login --profile 401rgroup` first.

1. **API smoke + contract test** (writes two `smoketest-` upload prefixes and, with `--with-label`,
   one synthetic label without a shadow; see the script header):
   ```bash
   cd infrastructure/environments/dev
   BASE=$(terraform output -raw api_invoke_url) KEY=$(terraform output -raw api_key_value)
   cd ../../..
   bash scripts/verify-api.sh --with-label --cleanup --out docs/evidence/api-contract-dev-$(date +%F).txt "$BASE" "$KEY"
   ```
2. **(Optional) a new pipeline run**, if the existing candidate is not wanted. Costs GPU time:
   `python ml/pipeline/pipeline.py start --modality heart` (see [retrain-runbook.md](retrain-runbook.md)).
   Watch `ml-events` in Loki; `e2e-ml-status.sh heart` shows the gate when Evaluate ends.
3. **Approve the passed candidate** (heart v2 today). This starts a **real heart shadow trial in dev**:
   phones download it as the hidden shadow, and labels with a shadow result count toward it.
   ```bash
   ARN=$(aws sagemaker list-model-packages --model-package-group-name ai-for-life-dev-heart \
     --query 'ModelPackageSummaryList[?ModelApprovalStatus==`PendingManualApproval`].ModelPackageArn | [0]' \
     --output text --profile 401rgroup --region us-east-2)
   aws sagemaker update-model-package --model-package-arn "$ARN" --model-approval-status Approved \
     --approval-description "e2e ml pipeline test" --profile 401rgroup --region us-east-2
   ```
   Expect within a minute: the email "DxAI shadow trial started: heart <version>", a
   `models/heart/shadow.json`, and `e2e-ml-status.sh heart "$BASE" "$KEY"` showing `shadow -> 200 <version>`.
4. **Phone:** in the app, Settings → "Check for model updates". `adb logcat -s DxAI/ModelUpdate`
   should show `heart shadow: installed <version>`. Then fill in
   [evidence/phone-current-vs-shadow.md](evidence/phone-current-vs-shadow.md) (run the on-phone test
   set with both models).
5. **End of the test:** leave the trial running (it is the real next model) or retire it with the
   command in the "shadow trial started" email.

## Status (2026-12-14)

- `dev` applied: `model-publish` logs now ship to Loki (1 added, 0 changed, 0 destroyed).
- USER STEP 1 done: 69/69 checks passed on dev ([evidence](evidence/api-contract-dev-2026-12-14.txt)); the
  two smoketest upload prefixes were removed, the one synthetic label (`smoketest-label-0001`, no shadow) kept.
- USER STEPS 3–4 (approve heart v2, phone check) are still open.
