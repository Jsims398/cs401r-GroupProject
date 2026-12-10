# Shadow model operations (ML engineer runbook)

A new model never replaces the one phones run. It first runs as a **shadow** next to the
current model, phones compare both on exams that clinicians later label, and a person decides
using the emailed counts. Nothing is promoted or retired automatically.

## 1. First-time apply order (real AWS)

1. `infrastructure/environments/dev-retrain` FIRST. It creates the SNS topic
   `<project>-<environment>-ml-alerts`, which `dev` looks up by name.
2. Then `infrastructure/environments/dev`. It creates the `model-admin` Lambda.

Shadow-mode publishing needs model-admin only at runtime, not at apply time. Subscribe your
address with `alert_emails` in the dev-retrain tfvars and confirm the subscription email.

**Apply the two stacks back to back.** Applying dev-retrain switches the live `PUBLISH_MODE` to `shadow`
(the new default). Until `dev` is applied, the `model-admin` Lambda does not exist, so an Approved package in
that window fails with "publish FAILED" and burns a version number. Either run the two applies one right
after the other, or set `publish_mode = "stage"` for the first dev-retrain apply and switch it to `shadow`
after `dev` is applied.

**Fresh account (neither stack exists yet).** The stacks look each other up: dev-retrain reads dev's KMS
key and buckets, and dev reads dev-retrain's `ml-alerts` topic. Bootstrap with targeted applies:

1. In `environments/dev`: `terraform apply -target=module.kms -target=module.data_bucket -target=module.artifacts_bucket`
   (check the module names with `terraform state list` or main.tf).
2. In `environments/dev-retrain`: a full apply (use `publish_mode = "stage"` until dev is complete).
3. In `environments/dev`: a full apply, then set `publish_mode = "shadow"` in dev-retrain and apply it again.

## 2. The emails

| Subject | Meaning |
|---|---|
| `DxAI shadow trial started: <m> <v>` | The retrain pipeline published an Approved model as a shadow. Lists any trials it replaced. |
| `DxAI model publish FAILED` | The publish or model-admin step errored. The lock is released; retry. |
| `[AI for Life] <m> shadow <v>: ready to promote` | Trial finished and the shadow is significantly better. Needs a human decision. |
| `[AI for Life] <m> shadow <v>: should retire` | Trial finished and the shadow did not win (not better, or hit the label cap). |
| `[AI for Life] shadow trials daily: N running` | Daily status of every running trial. Not an action request. |

### Reading the counts

Each labelled exam is scored for both models against the clinician's label:

- `both right`, `both wrong`: no information about which model is better.
- `only current right` vs `only shadow right`: the discordant pairs. Only these matter.
- `n`: labelled exams in the trial. A decision is only made once `n` reaches the minimum
  (`trial_n_min`, default 50); a non-winner is retired at `trial_n_max` (default 200).
- `McNemar exact test: p`: probability of a split at least this lopsided if the models were
  equally good. Below `trial_p_max` (default 0.05) with more `only shadow right` means promote.
  A small p with more `only current right` means the shadow is worse: retire.
- The by-truth-source and by-reviewer rows show whether one reviewer or label source drives
  the result. Look before promoting.

## 3. The three commands

Run from the repo root. The function name comes from `terraform output model_admin_function_name`
in `infrastructure/environments/dev`, or set `ADMIN_FUNCTION`.

```bash
# hand-published bundle -> shadow trial (does not touch current.json)
scripts/publish-model.sh --slot shadow <modality> <bundle-dir|.tar.bz2> [version]

scripts/publish-model.sh --promote <modality> <version>   # shadow becomes the current model
scripts/publish-model.sh --retire  <modality> <version>   # drop the shadow
```

A published `[version]` must be `YYYY-MM-DD` or `YYYY-MM-DD.N` (default: today's UTC date).
The phone app refuses any other name, so the script and the Lambda both reject it up front.

For `--promote`/`--retire`, `<version>` must be the running shadow's version; otherwise the Lambda refuses and changes
nothing (for example `shadow is 2026-12-08, not 2026-12-09; nothing changed`). The script
exits 1 on any refusal.

Without the script (what the emails print), or as a Lambda console "Test" event:

```bash
aws lambda invoke --function-name <model-admin-function> --cli-binary-format raw-in-base64-out \
  --payload '{"action":"promote","modality":"skin","version":"2026-12-08"}' out.json
cat out.json     # {"ok": true, ...}; on refusal check the invoke output for FunctionError, and out.json for errorMessage
```

```json
{"action": "publish_shadow", "modality": "skin", "version": "2026-12-08"}
```

`action` is `publish_shadow`, `promote` or `retire`. `publish_shadow` requires the version to
be already published (`publish.json` in S3); a newer shadow supersedes any older trial.

### Rollback

If a promoted model turns out bad, re-point current at a previously published version:

```bash
scripts/publish-model.sh --rollback <modality> <version>
```

## 4. What phones do

Phones check once a day.

- **publish_shadow:** the phone downloads the shadow bundle into its shadow slot and starts
  running both models side by side.
- **promote:** the shadow becomes `current.json`. Phones already holding that bundle reuse the
  files instead of downloading again. On the next daily check the phone clears its shadow slot.
- **retire:** the shadow pointer is removed; on the next daily check the phone clears its
  shadow slot and keeps the current model.
- **--rollback:** `current.json` is rewritten with a fresh `publishedAt`, so phones accept the
  downgrade on the next daily check.

### Closed shadows and late labels

When a shadow is promoted, retired or superseded, model-admin also writes a tombstone row
(`pair = ~closed#<shadow version>`, status `promoted`/`retired`/`superseded`) in the trials table. A label that
arrives later for that shadow is stored but not counted and cannot open a new trial. Ignore these rows when you
list the table by hand; the digest does.

## 5. Troubleshooting

**Promote or retire fails with "no shadow running", but the trial rows still show open.**
The Lambda deletes `shadow.json` first and then closes the trial rows. If it failed between the
two (for example a DynamoDB error), re-running is refused because there is no shadow any more.
Fix the rows by hand. For every row of the trials table (`<prefix>-shadow-trials`, key
`modality` + `pair`) whose `pair` ends `#<version>` and whose `status` is `open` or `decided`:

```bash
aws dynamodb update-item --table-name <prefix>-shadow-trials \
  --key '{"modality":{"S":"<modality>"},"pair":{"S":"<current>#<version>"}}' \
  --update-expression 'SET #s = :new'   --condition-expression 'attribute_exists(pair)' \
  --expression-attribute-names '{"#s":"status"}' \
  --expression-attribute-values '{":new":{"S":"promoted"}}'     # or "retired"
```

Find the rows with `aws dynamodb query --table-name <prefix>-shadow-trials --key-condition-expression 'modality = :m' --expression-attribute-values '{":m":{"S":"<modality>"}}'`.
Use `promoted` if you were promoting, `retired` if retiring.

Then write the shadow's "closed" marker (tombstone), so late labels for it are not counted.
Do this even when there were no trial rows to fix:

```bash
aws dynamodb put-item --table-name <prefix>-shadow-trials   --item '{"modality":{"S":"<modality>"},"pair":{"S":"~closed#<version>"},"status":{"S":"promoted"}}'   # or "retired"
```

The same marker is missing if `publish_shadow` failed after switching `shadow.json`: re-running it
does not mark the shadow it replaced. Write the marker for that old version with `"superseded"`.

**`publish_shadow` refuses with "was already promoted/retired/superseded".** That version was a
shadow before and its trial is closed for good. Publish the model under a new version.

**`FunctionError` and no `ok`.** Read `errorMessage` in `out.json`; refusals are plain
sentences and happen before any write.
