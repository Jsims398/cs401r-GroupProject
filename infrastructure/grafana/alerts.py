"""Grafana alert rules for AI for Life, kept as code.

    python infrastructure/grafana/alerts.py build [out.json]   # write the rule group (default alerts.json)
    python infrastructure/grafana/alerts.py apply              # create folder, contact point, rule group

`apply` needs GRAFANA_URL (e.g. https://<stack>.grafana.net) and GRAFANA_TOKEN (a service-account
token with the Editor role; only an org admin can create one). ALERT_EMAIL (comma-separated) is used
for the contact point and never written to the repo. Re-running `apply` replaces the group, so it is
idempotent. Without a token, create the same rules by hand from docs/alerts.md.

Rules are Grafana-managed and route straight to the "AI for Life email" contact point
(notification_settings), so the shared stack's notification policy tree is left alone.
Test each rule once with scripts/trigger-alert.sh (see docs/alerts.md).
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ENV = "dev"
PREFIX = f"ai-for-life-{ENV}"
REGION = "us-east-2"
LOKI = "grafanacloud-logs"
CLOUDWATCH = "bg70rj6x475kwc"
FOLDER_UID, FOLDER_TITLE = "ai-for-life", "AI for Life"
GROUP = f"ai-for-life-{ENV}"
RECEIVER = "AI for Life email"
ACCOUNT_CONCURRENCY = 10   # Lambda account limit in us-east-2 (raise the threshold after the quota increase)

API = f'{{env="{ENV}", service="api-gateway"}} | json | __error__=""'


def loki(expr: str, seconds: int) -> dict:
    return {"refId": "A", "datasourceUid": LOKI, "relativeTimeRange": {"from": seconds, "to": 0},
            "model": {"refId": "A", "expr": expr, "queryType": "instant", "editorMode": "code",
                      "intervalMs": 60000, "maxDataPoints": 43200}}


def cloudwatch(metric: str, stat: str, dimensions: dict | None = None, seconds: int = 900) -> dict:
    return {"refId": "A", "datasourceUid": CLOUDWATCH, "relativeTimeRange": {"from": seconds, "to": 0},
            "model": {"refId": "A", "region": REGION, "namespace": "AWS/Lambda", "metricName": metric,
                      "statistic": stat, "dimensions": dimensions or {}, "matchExact": True,
                      "period": "60", "queryMode": "Metrics", "metricQueryType": 0, "metricEditorMode": 0,
                      "id": "", "expression": "", "intervalMs": 60000, "maxDataPoints": 43200}}


def expressions(op: str, threshold: float, reducer: str) -> list:
    return [
        {"refId": "B", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
         "model": {"refId": "B", "type": "reduce", "expression": "A", "reducer": reducer,
                   "settings": {"mode": "replaceNN", "replaceWithValue": 0}}},
        {"refId": "C", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
         "model": {"refId": "C", "type": "threshold", "expression": "B",
                   "conditions": [{"evaluator": {"type": op, "params": [threshold]}}]}},
    ]


def rule(uid, title, query, op, threshold, summary, *, reducer="last", for_="0m", no_data="OK",
         severity="warning", how_to_test=""):
    return {
        "for": for_,
        "labels": {"project": "ai-for-life", "env": ENV, "severity": severity},
        "annotations": {"summary": summary, "runbook_url": "docs/alerts.md", "how_to_test": how_to_test},
        "grafana_alert": {
            "uid": uid, "title": title, "condition": "C",
            "data": [query, *expressions(op, threshold, reducer)],
            "no_data_state": no_data, "exec_err_state": "Error",
            "notification_settings": {"receiver": RECEIVER},
        },
    }


RULES = [
    rule("afl-dev-api-5xx", "API 5xx rate > 1%",
         loki(f'sum(count_over_time({API} | status=~"5.." [5m])) / sum(count_over_time({API} [5m]))', 300),
         "gt", 0.01, "More than 1% of API requests in the last 5 minutes returned 5xx.",
         severity="critical", how_to_test="scripts/trigger-alert.sh api-5xx"),
    rule("afl-dev-api-429", "API 429 spike",
         loki(f'sum(count_over_time({API} | status="429" [5m]))', 300),
         "gt", 5, "More than 5 requests throttled (429) by the usage plan in 5 minutes: a client is over "
                  "5 req/s or the plan is too small.",
         how_to_test="scripts/trigger-alert.sh api-429  (or loadtest PROFILE=throttle for 30 s)"),
    rule("afl-dev-lambda-errors", "Lambda errors or timeouts",
         loki(f'sum(count_over_time({{env="{ENV}", source="lambda"}} |~ '
              '"Task timed out|\\\\[ERROR\\\\]|Traceback \\\\(most recent call last\\\\)|Runtime\\\\.ExitError" [5m]))',
              300),
         "gt", 0, "A Lambda logged an error, a traceback or a timeout in the last 5 minutes "
                  "(the log line's `service` label says which).",
         severity="critical", how_to_test="scripts/trigger-alert.sh lambda-error"),
    rule("afl-dev-lambda-throttles", "Lambda throttles > 0",
         cloudwatch("Throttles", "Sum"), "gt", 0,
         "Lambda refused invocations for lack of concurrency (account limit "
         f"{ACCOUNT_CONCURRENCY}). The app sees 5xx/429 and log shipping is delayed.",
         reducer="max", severity="critical",
         how_to_test="no safe trigger in dev: set the threshold to -1 in the UI, wait for the email, set it back"),
    rule("afl-dev-lambda-concurrency", "Lambda concurrency near the account limit",
         cloudwatch("ConcurrentExecutions", "Maximum"), "gte", int(ACCOUNT_CONCURRENCY * 0.8),
         f"Peak concurrent Lambda executions reached 80% of the account limit ({ACCOUNT_CONCURRENCY}).",
         reducer="max",
         how_to_test="k6 steps profile (loadtest/README.md) usually peaks at ~8; or lower the threshold to 1"),
    rule("afl-dev-forwarder-errors", "Log forwarder errors",
         cloudwatch("Errors", "Sum", {"FunctionName": f"{PREFIX}-log-forwarder"}), "gt", 0,
         "The log forwarder failed (its own logs are not shipped, to avoid a loop): Loki may be missing "
         f"logs. Check /aws/lambda/{PREFIX}-log-forwarder in CloudWatch.",
         reducer="max", how_to_test="set the threshold to -1 in the UI, wait for the email, set it back"),
    rule("afl-dev-ml-failed", "SageMaker / Glue job failed",
         loki(f'sum(count_over_time({{env="{ENV}", service="ml-events"}} |~ '
              '"\\"(currentPipelineExecutionStatus|currentStepStatus|TrainingJobStatus|ProcessingJobStatus|state)'
              '\\":\\"(Failed|FAILED|TIMEOUT|ERROR)\\"" [15m]))', 900),
         "gt", 0, "A SageMaker pipeline, step, training/processing job or Glue job failed in the last 15 "
                  "minutes. A failed Register step with gate reasons means the candidate did not beat the "
                  "champion (expected sometimes).",
         how_to_test="scripts/trigger-alert.sh ml-failed"),
    rule("afl-dev-no-logs", "No logs from dev for 90 minutes",
         loki(f'sum(count_over_time({{env="{ENV}"}} [90m])) or vector(0)', 5400),
         "lt", 1, "Nothing reached Loki from env=dev in 90 minutes although the retrain trigger logs every "
                  "hour: log shipping (forwarder, subscription filters or Loki token) is broken.",
         for_="5m", no_data="Alerting", severity="critical",
         how_to_test="set the threshold to 1000000 in the UI for one evaluation, then set it back"),
]


def group() -> dict:
    return {"name": GROUP, "interval": "1m", "rules": RULES}


def _call(method: str, path: str, body=None) -> tuple:
    url = os.environ["GRAFANA_URL"].rstrip("/") + path
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {os.environ['GRAFANA_TOKEN']}",
                                          "Content-Type": "application/json", "X-Disable-Provenance": "true"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def apply() -> None:
    status, _ = _call("GET", f"/api/folders/{FOLDER_UID}")
    if status == 404:
        status, text = _call("POST", "/api/folders", {"uid": FOLDER_UID, "title": FOLDER_TITLE})
        print(f"folder: {status} {text[:120]}")
    status, text = _call("GET", "/api/v1/provisioning/contact-points?name=" + urllib.request.quote(RECEIVER))
    if status == 200 and json.loads(text):
        print(f"contact point '{RECEIVER}' exists")
    elif os.environ.get("ALERT_EMAIL"):
        status, text = _call("POST", "/api/v1/provisioning/contact-points",
                             {"name": RECEIVER, "type": "email",
                              "settings": {"addresses": os.environ["ALERT_EMAIL"].replace(",", ";")}})
        print(f"contact point: {status}" + ("" if status < 300 else f" {text[:200]} -> create it in the UI"))
    else:
        print(f"contact point '{RECEIVER}' missing: set ALERT_EMAIL or create it in the UI first")
    status, text = _call("POST", f"/api/ruler/grafana/api/v1/rules/{FOLDER_UID}", group())
    print(f"rule group {GROUP}: {status} {text[:300]}")
    if status >= 300:
        sys.exit(1)


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("alerts.json")
        out.write_text(json.dumps(group(), indent=1) + "\n", encoding="utf-8")
        print(f"wrote {out} ({len(RULES)} rules)")
    elif cmd == "apply":
        apply()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
