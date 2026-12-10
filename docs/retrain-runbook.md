# Automatic retraining — runbook

How the retraining loop is deployed and operated. The design is [architecture.md](architecture.md) §15.

**In one line:** every hour a Lambda counts new clinician labels per modality; at 20 it snapshots them
and starts that modality's SageMaker pipeline; a model that wins goes through the shadow-release PRs,
and once a person approves it, a second Lambda points `models/<modality>/current.json` at it.

| Piece | Name | Code |
|---|---|---|
| Hourly check | Lambda `ai-for-life-dev-retrain-trigger`, rule `ai-for-life-dev-retrain-check` | `services/retrain/trigger.py`, `feedback.py` |
| Publish on approval | Lambda `ai-for-life-dev-model-publish`, rule `ai-for-life-dev-model-approved` | `services/retrain/publish.py` |
| Alerts | SNS `ai-for-life-dev-ml-alerts`, rule `ai-for-life-dev-pipeline-failed` | — |
| Infrastructure | `infrastructure/modules/retrain`, deployed by `infrastructure/environments/dev-retrain` | — |

## Deploy or update

Its own Terraform state (`dev-retrain/terraform.tfstate` in the usual state bucket), so it never
touches the `dev` stack. Terraform cannot read `aws login` sessions; use the `credential_process`
profile (`group-tf`, see README).

```bash
cd infrastructure/environments/dev-retrain
sed "s/YOUR_ACCOUNT_ID/$(aws sts get-caller-identity --query Account --output text --profile group)/" \
  backend.tf.example > backend.tf            # once
cp terraform.tfvars.example terraform.tfvars # once; add alert_emails (gitignored)
AWS_PROFILE=group-tf terraform init
AWS_PROFILE=group-tf terraform plan          # check it only touches module.retrain.*
AWS_PROFILE=group-tf terraform apply
```

Each address in `alert_emails` gets a confirmation email from AWS; nothing arrives until it is confirmed.

## Settings (`terraform.tfvars`)

| Variable | Default | Meaning |
|---|---|---|
| `retrain_threshold` | `20` | New labelled exams per modality that start a run |
| `count_sources` | `["confirmed","review"]` | Which `truthSource` values count. `["confirmed"]` = only diagnoses from follow-up |
| `start_pipelines` | `true` | `false` = the trigger only reports `dry_run` |
| `publish_mode` | `shadow` | `shadow`: stage the bundle and start a shadow trial (phones keep the current model). `pointer`: an approved model replaces `current.json`. `stage`: upload the bundle only, a person points phones at it. `off`: report only |
| `model_admin_function_name` | `<project>-<environment>-model-admin` | The model-admin Lambda that `shadow` mode invokes (`publish_shadow`) |
| `alert_emails` | `[]` | Who gets the emails |

## Check what it is doing

```bash
# What would happen right now (counts per modality, and the action it would take)
aws lambda invoke --function-name ai-for-life-dev-retrain-trigger --payload '{}' \
  --cli-binary-format raw-in-base64-out --profile group out.json && cat out.json

# Recent decisions (Git Bash: MSYS_NO_PATHCONV=1 stops it rewriting the log group path)
MSYS_NO_PATHCONV=1 aws logs tail /aws/lambda/ai-for-life-dev-retrain-trigger --since 1d --profile group
MSYS_NO_PATHCONV=1 aws logs tail /aws/lambda/ai-for-life-dev-model-publish  --since 7d --profile group
```

Invoking the trigger by hand is safe: it does the same as the hourly run (it can start a pipeline if
one is due).

| Trigger action | Meaning |
|---|---|
| `wait` | Fewer than `retrain_threshold` new labels |
| `no_pipeline` | Enough labels, but `ai-for-life-dev-<modality>` is not deployed yet |
| `candidate_in_review` | A model of this modality is `PendingManualApproval` (shadow PR, trial or promote PR open). Retraining waits so the trial is not superseded |
| `gpu_busy` | A DxAI pipeline is running; one GPU job at a time. Tried again next hour |
| `dry_run` | `start_pipelines = false` |
| `started` | Snapshot written, pipeline started, email sent |
| `error` | See the log and the email; other modalities were still checked |

## Data it writes

`s3://ai-for-life-dev-data-<account>/datasets/<modality>/app_feedback/<YYYYMMDDTHHMMSSZ>/`: a full copy
of every usable labelled exam (`<examId>/` with input, `metadata.json`, `label.json`), `labels.csv`,
`_source.json` (counts of skipped labels by reason), `_manifest.json` (written last). Next to it,
`<name>.started.json` records the pipeline execution. Snapshots are never changed or deleted.
Verify one like any dataset: `python ml/datasets/manifest.py verify <local copy>` (only inside AWS:
this is patient data).

## Shadow mode (default)

With `publish_mode = "shadow"` an `Approved` pipeline model does not replace what phones run. The publish
Lambda writes the bundle and `publish.json` (no `current.json`), then invokes the model-admin Lambda with
`{"action":"publish_shadow","modality":"<m>","version":"<v>"}`. That opens a new shadow trial and retires
the trials it replaces. The email "DxAI shadow trial started: <m> <v>" lists the replaced trials and the
two commands for the end of the trial (`promote` makes it the current model, `retire` drops it). If the
admin Lambda errors, the email is "DxAI model publish FAILED" and the lock is released, so a retry can run.

Order of first deploy: apply `infrastructure/environments/dev-retrain` FIRST (it creates the
`<project>-<environment>-ml-alerts` topic, which `dev` looks up by name), then `infrastructure/environments/dev`
(it creates model-admin). Shadow-mode publishing needs model-admin only at runtime, not at apply time; the
publish role is only allowed to invoke `<project>-<environment>-model-admin`. See
[model-shadow-ops.md](model-shadow-ops.md) section 1 for the fresh-account bootstrap and for applying the two
stacks back to back.

Known limit: shadow mode calls `publish_shadow` first and `update_model_package` after. If `update_model_package`
fails after `publish_shadow` succeeded and the publish is retried, the retry burns a new version number and
supersedes the shadow that was just started (harmless while the new trial has no labels, but it leaves an
orphan bundle).

## Publishing and rollback

When a pipeline model is `Approved`, the publish Lambda writes
`models/<modality>/<version>/<modality>-<version>.tar.bz2`, `publish.json`, then `current.json`, sets
the spec's `release_version` to the package version, and records `published_version` /
`replaced_version` on the package. The email names the rollback command:

```bash
bash scripts/publish-model.sh --rollback <modality> <previous version>
```

It never publishes `baseline-1` (`source=app`), a retired package, or a model whose classes / heads /
outputs differ from the live model (email: "approved but NOT published"; publish by hand with
`scripts/publish-model.sh` once the app supports it).

## Moving into the `dev` stack later

Once the model-distribution branch is merged, the module can move into `environments/dev`:

1. add the `module "retrain"` block to `environments/dev/main.tf` (bucket names and key from the
   existing modules);
2. `terraform state mv -state=<dev-retrain state> -state-out=<dev state> module.retrain module.retrain`
   (pull both states locally first), or `terraform state rm` here and `import` blocks in dev;
3. `terraform plan` in dev must show no changes for `module.retrain`;
4. delete `environments/dev-retrain` and its state object.

## Tear down

`AWS_PROFILE=group-tf terraform destroy` in `environments/dev-retrain`. It removes the Lambdas, rules,
roles and topic. Snapshots and published models stay in S3.
