#!/usr/bin/env bash
# e2e-ml-status.sh — READ-ONLY view of one modality's ML loop on real AWS, stage by stage.
#
#   AWS_PROFILE=401rgroup scripts/e2e-ml-status.sh <heart|lung|ear|skin> [base-url api-key]
#
# Shows: feedback snapshots the retrain trigger started runs on, the latest pipeline executions
# with each step and its failure reason, the gate decision in that run's evaluation.json, the
# model packages in the registry, the published current/shadow pointers and, given an API base
# URL and key, what POST models/{modality}/latest serves to phones. It never starts, approves,
# publishes or deletes anything (the steps that do are USER STEPs in docs/e2e-ml-pipeline.md).
set -uo pipefail
export MSYS_NO_PATHCONV=1

M="${1:-}"; BASE="${2:-}"; KEY="${3:-}"
case "$M" in heart|lung|ear|skin) ;; *) sed -n '2,10p' "$0"; exit 2 ;; esac
[ "${AWS_PROFILE:-}" = "default" ] && { echo "refusing the default profile (personal account)" >&2; exit 2; }
REGION="${AWS_REGION:-us-east-2}"; ENV="${ENV:-dev}"; P="ai-for-life-$ENV"
PY=python; command -v python >/dev/null || PY=python3
aws_() { aws "$@" --region "$REGION"; }

DATA=$(aws_ s3api list-buckets --query "Buckets[?starts_with(Name,'$P-data-')].Name | [0]" --output text)
ART=$(aws_ s3api list-buckets --query "Buckets[?starts_with(Name,'$P-artifacts-')].Name | [0]" --output text)

echo "== $M  ($(date -u +%Y-%m-%dT%H:%M:%SZ))"
echo
echo "1. Feedback snapshots with a started run (datasets/$M/app_feedback/*.started.json)"
aws_ s3api list-objects-v2 --bucket "$DATA" --prefix "datasets/$M/app_feedback/" \
  --query "Contents[?ends_with(Key,'.started.json')].[LastModified,Key]" --output text 2>/dev/null | tail -3 \
  | grep -v '^None$' | sed 's/^/   /' | grep . || echo "   none (no run was started from app labels yet)"
echo
echo "2. Pipeline $P-$M: latest executions"
EXECS=$(aws_ sagemaker list-pipeline-executions --pipeline-name "$P-$M" --max-results 3 \
  --query 'PipelineExecutionSummaries[].[PipelineExecutionArn,PipelineExecutionStatus,StartTime,PipelineExecutionDisplayName]' --output text)
LATEST=""
while IFS=$'\t' read -r arn status start name; do
  [ -z "$arn" ] && continue
  [ -z "$LATEST" ] && LATEST="${arn##*/}"
  echo "   ${start:0:16}  $status  $name  ${arn##*/}"
  aws_ sagemaker list-pipeline-execution-steps --pipeline-execution-arn "$arn" --sort-order Ascending \
    --query 'PipelineExecutionSteps[].[StepName,StepStatus,FailureReason]' --output text \
    | awk -F'\t' '{ r = ($3 == "None" ? "" : "  " substr($3, 1, 200)); printf "      %-9s %s%s\n", $1, $2, r }'
done <<< "$EXECS"
echo
echo "3. Gate decision of the latest run (models/$M/runs/$LATEST/evaluation/evaluation.json)"
aws_ s3 cp "s3://$ART/models/$M/runs/$LATEST/evaluation/evaluation.json" - 2>/dev/null | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
r = lambda m: {k: round(v, 4) for k, v in (m or {}).items() if isinstance(v, float)}
print("   candidate", r(d["candidate"]["metrics"]))
print("   champion ", r((d.get("champion") or {}).get("metrics")), (d.get("champion") or {}).get("release_version"))
print("   passed   ", d["gate"]["passed"], "(quick run)" if d.get("quick") else "")
for c in d["gate"]["checks"]:
    print("     ", "OK  " if c["ok"] else "FAIL", c["check"])
' || echo "   no evaluation.json (the run stopped before Evaluate)"
echo
echo "4. Registry $P-$M"
aws_ sagemaker list-model-packages --model-package-group-name "$P-$M" \
  --query 'ModelPackageSummaryList[].[ModelPackageVersion,ModelApprovalStatus,CreationTime]' --output text \
  | sed 's/^/   v/'
echo
echo "5. Published pointers (what model-dist serves)"
for slot in current shadow; do
  aws_ s3 cp "s3://$ART/models/$M/$slot.json" - 2>/dev/null \
    | "$PY" -c 'import json,sys; d=json.load(sys.stdin); print("   '"$slot"'", d["version"], "publishedAt", d["publishedAt"], "sha256", d["sha256"][:12])' 2>/dev/null \
    || echo "   $slot: none"
done
if [ -n "$BASE" ] && [ -n "$KEY" ]; then
  echo
  echo "6. POST models/$M/latest (what the phone downloads)"
  for slot in current shadow; do
    out=$(curl -sS -X POST "${BASE%/}/models/$M/latest" -H "x-api-key: $KEY" -H 'Content-Type: application/json' \
      -d "{\"slot\":\"$slot\"}" -w '\n%{http_code}')
    echo "   $slot -> $(printf '%s' "$out" | tail -1) $(printf '%s' "$out" | sed '$d' | grep -o '"version": *"[^"]*"')"
  done
fi
