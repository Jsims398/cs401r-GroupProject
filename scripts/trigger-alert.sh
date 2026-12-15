#!/usr/bin/env bash
# trigger-alert.sh — fire one Grafana alert rule once, to prove rule -> contact point -> email works.
#
#   AWS_PROFILE=401rgroup scripts/trigger-alert.sh <api-5xx|api-429|lambda-error|ml-failed> [env]
#
# Writes SYNTHETIC lines into the CloudWatch log group the rule reads; the subscription filter ships
# them to Loki like real ones. Nothing calls the API, touches S3/DynamoDB, a trial or a pipeline.
# Every line carries "smoketest" so it is easy to tell apart (and to exclude from dashboards).
# Lines go to a separate log stream named smoketest-alarm. The alert resolves by itself once the
# lines leave the rule's window (5 or 15 minutes).
#
# Rules without a safe trigger (Lambda throttles, concurrency, forwarder errors, no logs) are
# tested by changing the threshold in the Grafana UI once: see docs/alerts.md.
set -euo pipefail
export MSYS_NO_PATHCONV=1   # Git Bash: keep /aws/... log group names as they are

RULE="${1:-}"; ENV="${2:-dev}"
PREFIX="ai-for-life-$ENV"
REGION="${AWS_REGION:-us-east-2}"
STREAM="smoketest-alarm"
NOW_MS=$(($(date +%s) * 1000))
[ "${AWS_PROFILE:-}" = "default" ] && { echo "refusing the default profile (personal account)" >&2; exit 2; }

put() { # put <log group> <message>...
  local group="$1"; shift
  aws logs create-log-stream --log-group-name "$group" --log-stream-name "$STREAM" --region "$REGION" 2>/dev/null || true
  local events="" i=0
  for msg in "$@"; do
    events+="$( [ $i -gt 0 ] && printf ',' )$(python -c 'import json,sys; print(json.dumps({"timestamp": int(sys.argv[1]), "message": sys.argv[2]}))' "$((NOW_MS + i))" "$msg")"
    i=$((i + 1))
  done
  aws logs put-log-events --log-group-name "$group" --log-stream-name "$STREAM" --region "$REGION" \
    --log-events "[$events]" --query 'rejectedLogEventsInfo' --output text >/dev/null
  echo "wrote $# synthetic line(s) to $group / $STREAM"
}

access() { # access <status>: one API Gateway access-log line in the stage's JSON format
  printf '{"apiKeyId":"smoketest","errorMessage":"smoketest","httpMethod":"POST","integrationLatency":"1","integrationStatus":"%s","requestId":"smoketest-%s","requestTime":"%s","resourcePath":"/smoketest","responseLatency":"1","responseLength":"0","status":"%s"}' \
    "$1" "$RANDOM$RANDOM" "$NOW_MS" "$1"
}

case "$RULE" in
  api-5xx)
    put "/aws/apigateway/$PREFIX-access" "$(access 500)" "$(access 502)" ;;
  api-429)
    lines=(); for _ in 1 2 3 4 5 6 7 8; do lines+=("$(access 429)"); done
    put "/aws/apigateway/$PREFIX-access" "${lines[@]}" ;;
  lambda-error)
    put "/aws/lambda/$PREFIX-ingest" \
      "[ERROR]	$(date -u +%Y-%m-%dT%H:%M:%S.000Z)	smoketest	smoketest: synthetic error to test the Lambda errors alert" ;;
  ml-failed)
    put "/aws/events/$PREFIX-ml-events" \
      "{\"detail-type\":\"SageMaker Model Building Pipeline Execution Status Change\",\"source\":\"aws.sagemaker\",\"smoketest\":true,\"detail\":{\"pipelineArn\":\"smoketest\",\"currentPipelineExecutionStatus\":\"Failed\",\"previousPipelineExecutionStatus\":\"Executing\"}}" ;;
  *)
    sed -n '2,13p' "$0"; exit 2 ;;
esac
echo "expect the alert email within ~2-3 minutes (shipping + 1 m evaluation)"
