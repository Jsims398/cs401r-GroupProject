"""Builds infrastructure/grafana/ai-for-life-load.json. Run: python infrastructure/grafana/build_dashboard.py infrastructure/grafana/ai-for-life-load.json"""
import json
import sys

DS = {"type": "loki", "uid": "${loki}"}
API = '{env="$env", service="api-gateway"} | json | __error__=""'
REPORT = '{env="$env", source="lambda", kind="platform", service=~"$service"} |= "REPORT RequestId"'
DUR = REPORT + ' | regexp `\\tDuration: (?P<duration>[0-9.]+) ms` | __error__=""'

panels = []
pid = 0
y = 0


def nid():
    global pid
    pid += 1
    return pid


def row(title):
    global y
    panels.append({"type": "row", "title": title, "id": nid(), "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})
    y += 1


def target(expr, legend="", ref="A", instant=False):
    t = {"refId": ref, "datasource": DS, "expr": expr, "legendFormat": legend,
         "queryType": "instant" if instant else "range", "editorMode": "code"}
    return t


def ts(title, targets, x, w, h=8, unit="short", desc="", stack=False):
    panels.append({
        "type": "timeseries", "title": title, "id": nid(), "datasource": DS, "description": desc,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": targets,
        "fieldConfig": {"defaults": {"unit": unit, "custom": {
            "drawStyle": "line", "lineWidth": 2, "fillOpacity": 10, "spanNulls": True,
            "stacking": {"mode": "normal" if stack else "none"}}}, "overrides": []},
        "options": {"legend": {"displayMode": "table", "placement": "bottom",
                               "calcs": ["mean", "max"]}, "tooltip": {"mode": "multi"}},
    })


def stat(title, expr, x, w=4, unit="short", desc="", thresholds=None, decimals=None):
    th = thresholds or [{"color": "green", "value": None}]
    d = {"unit": unit, "thresholds": {"mode": "absolute", "steps": th}, "color": {"mode": "thresholds"}}
    if decimals is not None:
        d["decimals"] = decimals
    panels.append({
        "type": "stat", "title": title, "id": nid(), "datasource": DS, "description": desc,
        "gridPos": {"h": 4, "w": w, "x": x, "y": y},
        "targets": [target(expr, instant=True)],
        "fieldConfig": {"defaults": d, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "background", "graphMode": "none", "textMode": "value"},
    })


def logs(title, expr, x, w, h=10):
    panels.append({
        "type": "logs", "title": title, "id": nid(), "datasource": DS,
        "gridPos": {"h": h, "w": w, "x": x, "y": y},
        "targets": [target(expr)],
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
                    "enableLogDetails": True, "dedupStrategy": "none"},
    })


# ---------- summary ----------
row("Summary (selected time range)")
stat("API requests", f'sum(count_over_time({API} [$__range]))', 0)
stat("API p95 latency", f'quantile_over_time(0.95, {API} | unwrap responseLatency [$__range]) by ()', 4, unit="ms",
     thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1000}, {"color": "red", "value": 3000}])
stat("API 5xx rate", f'(sum(count_over_time({API} | status >= 500 [$__range])) or vector(0)) / sum(count_over_time({API} [$__range]))',
     8, unit="percentunit", decimals=2,
     thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 0.01}, {"color": "red", "value": 0.05}])
stat("Throttled (429)", f'sum(count_over_time({API} | status = 429 [$__range])) or vector(0)', 12,
     thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}])
stat("Lambda cold starts", f'sum(count_over_time({REPORT} |= "Init Duration" [$__range])) or vector(0)', 16)
stat("Lambda errors", '(sum(count_over_time({env="$env", source="lambda", level="error", service=~"$service"} [$__range])) or vector(0))'
     ' + (sum(count_over_time({env="$env", source="lambda", service=~"$service"} |= "Task timed out" [$__range])) or vector(0))', 20,
     thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}])
y += 4

# ---------- API ----------
row("API Gateway: the request path that has to scale")
ts("Requests per second by route",
   [target(f'sum by (httpMethod, resourcePath) (rate({API} [$__auto]))', "{{httpMethod}} {{resourcePath}}")],
   0, 12, unit="reqps", stack=True,
   desc="From API Gateway access logs. Climbs with load-test rate; flat while throttled.")
ts("Latency by route (p50 / p95 / p99)",
   [target(f'quantile_over_time(0.50, {API} | unwrap responseLatency [$__auto]) by (resourcePath)', "p50 {{resourcePath}}", "A"),
    target(f'quantile_over_time(0.95, {API} | unwrap responseLatency [$__auto]) by (resourcePath)', "p95 {{resourcePath}}", "B"),
    target(f'quantile_over_time(0.99, {API} | unwrap responseLatency [$__auto]) by (resourcePath)', "p99 {{resourcePath}}", "C")],
   12, 12, unit="ms",
   desc="responseLatency = total time API Gateway took. p95/p99 rising while requests/s rises = not scaling.")
y += 8
ts("Responses by status",
   [target(f'sum by (status) (rate({API} [$__auto]))', "{{status}}")],
   0, 8, unit="reqps", stack=True, desc="429 = usage-plan throttling; 5xx = Lambda/integration failure.")
ts("API Gateway overhead vs backend (p95)",
   [target(f'quantile_over_time(0.95, {API} | unwrap responseLatency [$__auto]) by ()', "response (total)", "A"),
    target(f'quantile_over_time(0.95, {API} | integrationLatency != "-" | unwrap integrationLatency [$__auto]) by ()', "integration (Lambda)", "B")],
   8, 8, unit="ms", desc="If the two lines are close, the time is spent in Lambda, not API Gateway.")
ts("Requests per API key",
   [target(f'sum by (apiKeyId) (rate({API} [$__auto]))', "{{apiKeyId}}")],
   16, 8, unit="reqps", desc="One key per app install/clinic shows whether load is spread or from one client.")
y += 8

# ---------- Lambda ----------
row("Lambda: functions behind the API")
ts("Invocations per second by function",
   [target(f'sum by (service) (rate({REPORT} [$__auto]))', "{{service}}")],
   0, 8, unit="ops", stack=True, desc="Counted from Lambda REPORT lines (one per invocation).")
ts("Duration p95 by function",
   [target(f'quantile_over_time(0.95, {DUR} | unwrap duration [$__auto]) by (service)', "{{service}}")],
   8, 8, unit="ms")
ts("Estimated concurrent executions (1 min avg)",
   [target(f'sum by (service) (sum_over_time({DUR} | unwrap duration [1m])) / 60000', "{{service}}")],
   16, 8, unit="short",
   desc="Sum of busy milliseconds per minute / 60,000 (Little's law). Compare with the account concurrency limit.")
y += 8
ts("Cold starts by function",
   [target(f'sum by (service) (count_over_time({REPORT} |= "Init Duration" [$__auto]))', "{{service}}")],
   0, 8, unit="short", stack=True, desc="New execution environments. Spikes when load ramps up faster than warm instances.")
ts("Cold-start init time p95",
   [target(f'quantile_over_time(0.95, {REPORT} |= "Init Duration" | regexp `Init Duration: (?P<init>[0-9.]+) ms` | unwrap init [$__auto]) by (service)', "{{service}}")],
   8, 8, unit="ms")
ts("Max memory used (MB) by function",
   [target(f'max_over_time({REPORT} | regexp `Max Memory Used: (?P<mem>[0-9]+) MB` | unwrap mem [$__auto]) by (service)', "{{service}}")],
   16, 8, unit="decmbytes", desc="Close to the configured memory size = raise memory (also raises CPU).")
y += 8
ts("Errors and timeouts by function",
   [target('sum by (service) (count_over_time({env="$env", source="lambda", level="error", service=~"$service"} [$__auto]))', "errors {{service}}", "A"),
    target('sum by (service) (count_over_time({env="$env", source="lambda", service=~"$service"} |= "Task timed out" [$__auto]))', "timeouts {{service}}", "B")],
   0, 12, unit="short", stack=True)
logs("Recent errors", '{env="$env", level=~"error|critical"}', 12, 12, h=8)
y += 8

# ---------- ML pipeline ----------
row("ML pipeline (SageMaker / Glue state changes)")
logs("Pipeline, training and Glue events",
     '{env="$env", service="ml-events"} | json | line_format "{{.detail_type}}  {{.detail_currentPipelineExecutionStatus}}{{.detail_currentStepStatus}}{{.detail_TrainingJobStatus}}{{.detail_state}}  {{.detail_stepName}}{{.detail_TrainingJobName}}{{.detail_jobName}}"',
     0, 12, h=8)
ts("Failed ML steps / jobs",
   [target('sum(count_over_time({env="$env", service="ml-events"} |~ "\\"(Failed|FAILED|Stopped|TIMEOUT)\\"" [$__auto]))', "failed")],
   12, 12, unit="short", desc="Pipeline steps, training/processing jobs or Glue jobs that ended badly.")
y += 8

dash = {
    "title": "AI for Life: load & scaling (Loki)",
    "uid": "ai-for-life-load",
    "tags": ["ai-for-life", "loki", "load"],
    "description": "Built from logs only (API Gateway access logs + Lambda REPORT lines). Source: infrastructure/grafana/.",
    "timezone": "browser",
    "schemaVersion": 39,
    "version": 1,
    "editable": True,
    "refresh": "30s",
    "time": {"from": "now-6h", "to": "now"},
    "templating": {"list": [
        {"type": "datasource", "name": "loki", "label": "Loki", "query": "loki",
         "current": {"text": "grafanacloud-logs", "value": "grafanacloud-logs"}},
        {"type": "query", "name": "env", "label": "env", "datasource": DS,
         "query": {"label": "env", "type": 1, "stream": ""}, "definition": "label_values(env)",
         "refresh": 2, "current": {"text": "dev", "value": "dev"}},
        {"type": "query", "name": "service", "label": "Lambda", "datasource": DS,
         "query": {"label": "service", "type": 1, "stream": '{env="$env", source="lambda"}'},
         "definition": 'label_values({env="$env", source="lambda"}, service)',
         "refresh": 2, "multi": True, "includeAll": True, "allValue": ".+",
         "current": {"text": "All", "value": "$__all"}},
    ]},
    "annotations": {"list": []},
    "panels": panels,
}

with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
    json.dump(dash, f, indent=2)
    f.write("\n")
print(len(panels), "panels")
