"""CloudWatch Logs subscription -> Grafana Loki push API.

Every log group we care about (Lambdas, API Gateway access logs, SageMaker jobs, Glue, the
SageMaker event log) gets a subscription filter that invokes this Lambda. It decodes the batch
and pushes it to Loki with a few low-cardinality labels so Grafana can filter by service.

Env:
  LOKI_URL               base URL, e.g. https://logs-prod-xx.grafana.net (no /loki/api/v1/push)
  LOKI_AUTH_SECRET_ARN   optional; secret JSON {"username": .., "password": ..} (basic auth) or
                         {"token": ..} (bearer); optional "tenant" -> X-Scope-OrgID
  NAME_PREFIX            e.g. ai-for-life-dev; stripped from Lambda names to get `service`
  ENVIRONMENT            e.g. dev

Raising on a failed push makes Lambda retry the async invocation (twice), so logs are not lost
on a short Loki outage.
"""
import base64
import gzip
import json
import logging
import os
import re
import urllib.request

from common.secrets import get_secret_string

log = logging.getLogger()
log.setLevel(logging.INFO)

_LAMBDA_LEVEL = re.compile(r"^\[(DEBUG|INFO|WARNING|ERROR|CRITICAL)\]")
_PLATFORM = ("START RequestId", "END RequestId", "REPORT RequestId", "INIT_START", "EXTENSION", "TELEMETRY")


def decode(event: dict) -> dict:
    """The CloudWatch Logs subscription payload: base64 + gzip JSON."""
    return json.loads(gzip.decompress(base64.b64decode(event["awslogs"]["data"])))


def labels_for(log_group: str, log_stream: str, prefix: str, env: str) -> dict:
    """Stream labels. Kept low-cardinality: no request IDs or log stream names as labels."""
    labels = {"env": env, "log_group": log_group}
    if log_group.startswith("/aws/lambda/"):
        fn = log_group[len("/aws/lambda/"):]
        labels |= {"source": "lambda", "service": fn[len(prefix) + 1:] if fn.startswith(prefix + "-") else fn}
    elif log_group.startswith("/aws/sagemaker/"):
        kind = log_group.split("/")[3]  # TrainingJobs | ProcessingJobs | Endpoints | ...
        labels |= {"source": "sagemaker", "service": f"sagemaker-{kind.lower()}",
                   "job": log_stream.split("/")[0]}
    elif log_group.startswith("/aws/apigateway/") or log_group.startswith("API-Gateway-Execution-Logs"):
        labels |= {"source": "apigateway", "service": "api-gateway"}
    elif log_group.startswith("/aws-glue/"):
        labels |= {"source": "glue", "service": "glue-" + log_group.rsplit("/", 1)[-1]}
    elif log_group.startswith("/aws/events/"):
        labels |= {"source": "eventbridge", "service": log_group.rsplit("/", 1)[-1].removeprefix(prefix + "-")}
    else:
        labels |= {"source": "other", "service": log_group.strip("/").replace("/", "-")}
    return labels


def level_and_kind(message: str) -> tuple[str, str]:
    """(level, kind): kind is `platform` for Lambda START/END/REPORT lines, else `app`."""
    if message.startswith(_PLATFORM):
        return "info", "platform"
    m = _LAMBDA_LEVEL.match(message)
    if m:
        return m.group(1).lower().replace("critical", "error"), "app"
    if message.lstrip().startswith("{"):
        try:
            body = json.loads(message)
            lvl = str(body.get("level") or body.get("levelname") or "info").lower()
            return lvl, "app"
        except ValueError:
            pass
    if re.search(r"\b(Traceback|ERROR|Exception)\b", message):
        return "error", "app"
    return "info", "app"


def to_loki(payload: dict, prefix: str, env: str) -> dict:
    """Build the Loki push body; one stream per (labels, level, kind)."""
    base = labels_for(payload["logGroup"], payload["logStream"], prefix, env)
    streams: dict[tuple, dict] = {}
    for e in payload.get("logEvents", []):
        msg = e["message"].rstrip("\n")
        level, kind = level_and_kind(msg)
        key = (level, kind)
        stream = streams.setdefault(key, {"stream": base | {"level": level, "kind": kind}, "values": []})
        stream["values"].append([str(int(e["timestamp"]) * 1_000_000), msg])
    for s in streams.values():
        s["values"].sort(key=lambda v: int(v[0]))
    return {"streams": list(streams.values())}


def headers(secret_arn: str | None) -> dict:
    h = {"Content-Type": "application/json"}
    if not secret_arn:
        return h
    auth = json.loads(get_secret_string(secret_arn))
    if auth.get("token"):
        h["Authorization"] = f"Bearer {auth['token']}"
    elif auth.get("username"):
        raw = f"{auth['username']}:{auth.get('password', '')}".encode()
        h["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    if auth.get("tenant"):
        h["X-Scope-OrgID"] = auth["tenant"]
    return h


def push(url: str, body: dict, hdrs: dict, opener=urllib.request.urlopen) -> int:
    url = url.rstrip("/")
    if not url.endswith("/loki/api/v1/push"):  # accept base URL or full push URL
        url += "/loki/api/v1/push"
    req = urllib.request.Request(url,
                                 data=json.dumps(body).encode(), headers=hdrs, method="POST")
    with opener(req, timeout=10) as resp:
        return resp.status


def handler(event: dict, context, opener=urllib.request.urlopen) -> dict:
    payload = decode(event)
    if payload.get("messageType") == "CONTROL_MESSAGE":
        return {"pushed": 0}
    url = os.environ.get("LOKI_URL", "")
    if not url:
        log.warning("LOKI_URL not set; dropping %d events", len(payload.get("logEvents", [])))
        return {"pushed": 0}
    body = to_loki(payload, os.environ.get("NAME_PREFIX", ""), os.environ.get("ENVIRONMENT", ""))
    status = push(url, body, headers(os.environ.get("LOKI_AUTH_SECRET_ARN") or None), opener)
    n = sum(len(s["values"]) for s in body["streams"])
    if status >= 300:
        raise RuntimeError(f"Loki push failed: HTTP {status}")
    return {"pushed": n, "status": status}
