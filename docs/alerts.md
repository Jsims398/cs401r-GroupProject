# Alerts (Grafana)

Eight Grafana-managed alert rules watch the dev environment. They are kept as code in
[`infrastructure/grafana/alerts.py`](../infrastructure/grafana/alerts.py) (generated JSON:
`alerts.json`, the ruler-API rule group). They live in folder **AI for Life**, group
`ai-for-life-dev`, and route straight to the contact point **AI for Life email**
(`notification_settings`). The Grafana stack is shared with another project, so the
notification policy tree is left alone.

| Rule | Source | Fires when | Severity | Test |
|---|---|---|---|---|
| API 5xx rate > 1% | Loki, API Gateway access logs | 5xx ÷ all requests over 5 min > 0.01 | critical | `trigger-alert.sh api-5xx` |
| API 429 spike | Loki, access logs | > 5 throttled requests in 5 min | warning | `trigger-alert.sh api-429` |
| Lambda errors or timeouts | Loki, every shipped Lambda | `[ERROR]`, a traceback, `Task timed out` or `Runtime.ExitError` in 5 min | critical | `trigger-alert.sh lambda-error` |
| Lambda throttles > 0 | CloudWatch `AWS/Lambda Throttles` (account) | any throttle in 15 min | critical | threshold flip |
| Lambda concurrency near the limit | CloudWatch `ConcurrentExecutions` max (account) | ≥ 8 of the 10 allowed | warning | k6 `steps` profile, or threshold flip |
| Log forwarder errors | CloudWatch `Errors` for `ai-for-life-dev-log-forwarder` | any error in 15 min | warning | threshold flip |
| SageMaker / Glue job failed | Loki, `service="ml-events"` | a pipeline, step, training, processing or Glue job state `Failed`/`FAILED`/`TIMEOUT`/`ERROR` in 15 min | warning | `trigger-alert.sh ml-failed` |
| No logs from dev for 90 minutes | Loki, `{env="dev"}` | no line at all in 90 min for 5 min (the retrain trigger logs hourly) | critical | threshold flip |

Notes on the choices:

- The **log forwarder's own logs are not shipped** (that would loop), so its health comes from
  CloudWatch metrics, and "no logs from dev" catches a forwarder or Loki token that fails silently.
- **4xx are not alerted.** 404 is the normal answer when a modality has no shadow, and it is most
  of the API's non-200 traffic (622 of 1,485 requests from Dec 11 to 14).
- **No traffic = no alert** for the API rules (`no_data_state = OK`): dev is idle most of the time.
- After the Lambda concurrency **quota increase**, change `ACCOUNT_CONCURRENCY` in `alerts.py`
  and apply again, or the concurrency rule will never fire.
- A failed Register step is often the **gate doing its job** (candidate not shown to be better);
  the email's step failure reason says which ([evidence/ml-gate-2026-12-11.md](evidence/ml-gate-2026-12-11.md)).

## Set up (Editor is enough, except for the token)

1. **Contact point** (UI): Alerting → Contact points → Add, name `AI for Life email`, type Email,
   the team's addresses. Send a test notification.
2. **Rules**, either way:
   - **With a token.** An org admin creates a service account with the Editor role and gives you a token. Then:
     ```bash
     export GRAFANA_URL=https://<stack>.grafana.net GRAFANA_TOKEN=<token>   # never commit these
     python infrastructure/grafana/alerts.py apply
     ```
     It creates the folder if needed and POSTs the whole group. Running it again replaces the group,
     so the repo stays the source of truth.
   - **By hand.** Create folder `AI for Life` (UID `ai-for-life`), then one rule per row above, with
     the query in `alerts.json` (`data[0].model.expr`, or the CloudWatch metric), *Reduce: last*
     (CloudWatch: max), the threshold, and the contact point under "Configure notifications".
3. Regenerate the JSON after editing `alerts.py`: `python infrastructure/grafana/alerts.py build`.

## Test each rule once (USER STEP)

`scripts/trigger-alert.sh` writes synthetic lines (marked `smoketest`) into the log group a rule
reads, in a stream named `smoketest-alarm`. The subscription filter ships them to Loki like real
lines. It never calls the API or touches data, trials or pipelines.

```bash
aws login --profile 401rgroup
AWS_PROFILE=401rgroup bash scripts/trigger-alert.sh api-5xx
AWS_PROFILE=401rgroup bash scripts/trigger-alert.sh api-429
AWS_PROFILE=401rgroup bash scripts/trigger-alert.sh lambda-error
AWS_PROFILE=401rgroup bash scripts/trigger-alert.sh ml-failed
```

Expect each email within 2–3 minutes and a "Resolved" one 5–15 minutes later. For the four
rules marked "threshold flip", set the threshold in the UI so the rule fires on today's values
(`Throttles > -1`, `ConcurrentExecutions >= 1`, forwarder `Errors > -1`, no-logs `< 1000000`).
Wait for the email, then set it back (or run `alerts.py apply` again). Record what arrived (rule, time fired, time resolved) in
`docs/evidence/grafana-alerts-test-<date>.md`.
