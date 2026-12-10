# Shadow release alert emails

**Date:** 2026-12-10 · **Environment:** `dev` (AWS us-east-2)

The ML engineer is kept informed by email through one SNS topic (`ai-for-life-dev-ml-alerts`).
Addresses are set in `alert_emails` in `infrastructure/environments/dev-retrain/terraform.tfvars`
(git-ignored), and each address must click the confirmation link AWS sends before it receives
anything. One address was subscribed on 2026-12-10.

| Email | Sent by | When |
|---|---|---|
| Shadow trial started | retrain publish Lambda | a retrained model is approved in SageMaker and becomes a shadow |
| Daily digest | trial-digest Lambda | every day at 15:00 UTC, only if a trial is running |
| Ready to promote / should retire | ingest Lambda | the moment a trial's statistics decide (once per trial) |

**How a trial decides.** Each clinician label scores both models: both right, only current right,
only shadow right, or both wrong. Once at least 50 labels are in (dev setting), McNemar's exact
test compares the "only current right" and "only shadow right" counts. If the shadow is right
more often and p < 0.05, the trial says "ready to promote". If 200 labels are reached without
that, it says "should retire". Nothing changes on phones until the engineer runs one of the
commands in the email.

## Live delivery test (2026-12-10)

1. Confirmed the email subscription on the `ai-for-life-dev-ml-alerts` topic.
2. Started a test skin shadow `2026-12-10.98` on dev (`publish-model.sh --slot shadow`).
3. On the emulator: downloaded the shadow, ran one skin exam, added a clinician label. The
   trial row `skin / 2026-12-04#2026-12-10.98` opened with `both_right = 1`.
4. Invoked the `ai-for-life-dev-trial-digest` Lambda by hand. It returned
   `{"sent": true, "trials": 1}` and the digest email arrived in the subscribed inbox.
5. Retired the shadow. The trial row is `retired`; skin `current.json` is still `2026-12-04`.

The digest as received:

![Daily digest email received from AWS Notifications](img/Email%20proof.png)

The "shadow trial started" and decision emails go through the same topic. They were not sent
live because they need a SageMaker model approval and a trial of at least 50 labels.

## Example emails

The examples below were produced by the deployed message code (`services/shadow_trials/report.py`
and `services/retrain/publish.py`) with **made-up counts**, because no real trial has reached
a decision yet. Reviewer IDs are replaced with placeholders.

### 1. Shadow trial started (retrain publish Lambda)

**Subject:** `DxAI shadow trial started: skin 2027-01-15`

```text
skin 2027-01-15 (package 7) is staged at s3://<artifacts-bucket>/models/skin/2027-01-15/skin-2027-01-15.tar.bz2 and is now a SHADOW trial. Phones keep 2026-12-04 until you promote it.
Shadow trials replaced: none

Promote (make it the current model):
aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"promote","modality":"skin","version":"2027-01-15"}' out.json

Retire (drop it):
aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"retire","modality":"skin","version":"2027-01-15"}' out.json
```

### 2. Daily digest (trial-digest Lambda, 15:00 UTC)

**Subject:** `[AI for Life] shadow trials daily: 2 running`

```text
Running shadow trials (n / minimum n, then both right / only current / only shadow / both wrong):

skin: 2026-12-04#2027-01-15 (open)
  n: 32/50
  counts: 21 / 2 / 6 / 3
  McNemar exact test: p = 0.2891

heart: 2026-12-04#2027-01-10 (decided)
  n: 52/50
  counts: 38 / 1 / 9 / 4
  McNemar exact test: p = 0.0215
  decision email sent; nothing changes until a person runs one of these:
  promote: aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"promote","modality":"heart","version":"2027-01-10"}' out.json
  retire: aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"retire","modality":"heart","version":"2027-01-10"}' out.json
```

### 3. Decision: ready to promote (ingest Lambda, when the trial rule decides)

**Subject:** `[AI for Life] heart shadow 2027-01-10: ready to promote`

```text
The heart shadow model 2027-01-10 finished its trial against 2026-12-04.
Result: ready to promote.

n: 52
both right: 38
only current right: 1
only shadow right: 9
both wrong: 4
McNemar exact test: p = 0.0215

By truth source (both right / only current / only shadow / both wrong):
  confirmed: 32 / 1 / 7 / 4
  review: 6 / 0 / 2 / 0

By reviewer (n / only current right / only shadow right):
  reviewer-A: 30 / 1 / 6
  reviewer-B: 22 / 0 / 3

Nothing changes until a person runs one of these commands.

Promote the shadow model:
aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"promote","modality":"heart","version":"2027-01-10"}' out.json

Retire the shadow model:
aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"retire","modality":"heart","version":"2027-01-10"}' out.json
```

### 4. Decision: should retire

**Subject:** `[AI for Life] lung shadow 2027-01-12: should retire`

```text
The lung shadow model 2027-01-12 finished its trial against 2026-12-04.
Result: should retire.

n: 200
both right: 150
only current right: 14
only shadow right: 11
both wrong: 25
McNemar exact test: p = 0.6900

By truth source (both right / only current / only shadow / both wrong):
  confirmed: 144 / 14 / 9 / 25
  review: 6 / 0 / 2 / 0

By reviewer (n / only current right / only shadow right):
  reviewer-A: 120 / 14 / 8
  reviewer-B: 80 / 0 / 3

Nothing changes until a person runs one of these commands.

Promote the shadow model:
aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"promote","modality":"lung","version":"2027-01-12"}' out.json

Retire the shadow model:
aws lambda invoke --function-name ai-for-life-dev-model-admin --cli-binary-format raw-in-base64-out --payload '{"action":"retire","modality":"lung","version":"2027-01-12"}' out.json
```

