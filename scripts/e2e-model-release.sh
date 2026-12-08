#!/usr/bin/env bash
# End-to-end check of the model-release dispatch on LocalStack ONLY.
# Needs: LocalStack up and environments/local applied (make local-validate).
# Never points at real AWS: every AWS call goes through awslocal.
set -euo pipefail

ENV_DIR=infrastructure/environments/local
FIXTURE=tests/services/fixtures/model_package_state_change.json
OUT_DIR=tests/e2e/.out
EVIDENCE=docs/evidence/model-release-e2e.txt
PY=.venv/bin/python; [ -x .venv/Scripts/python.exe ] && PY=.venv/Scripts/python.exe

tf_out() { terraform -chdir="$ENV_DIR" output -raw "$1"; }

FN=$(tf_out dispatch_function_name)
SECRET=$(tf_out dispatch_token_secret_arn)
PATTERN=$(tf_out event_pattern)
mkdir -p "$OUT_DIR"

"$PY" tests/e2e/github_stub.py 8765 &
STUB=$!
trap 'kill $STUB 2>/dev/null || true' EXIT
sleep 1

{
  echo "== AI for Life - model-release dispatch e2e (LocalStack) =="
  echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo
  echo "== put fake token (literal test-token) into $SECRET =="
  awslocal secretsmanager put-secret-value --secret-id "$SECRET" --secret-string test-token --query VersionId --output text >/dev/null
  echo "done"
  echo
  echo "== events test-event-pattern (rule pattern vs fixture) =="
  MATCH=$(awslocal events test-event-pattern --event-pattern "$PATTERN" --event "$(cat "$FIXTURE")" --query Result --output text)
  echo "match: $MATCH"
  [ "$MATCH" = "True" ] || [ "$MATCH" = "true" ] || { echo "FAIL: rule does not match fixture"; exit 1; }
  echo
  echo "== lambda invoke $FN with fixture =="
  awslocal lambda invoke --cli-read-timeout 300 --function-name "$FN" --payload "file://$FIXTURE" "$OUT_DIR/invoke.json" --query StatusCode --output text
  cat "$OUT_DIR/invoke.json"; echo
  grep -q '"dispatched": true' "$OUT_DIR/invoke.json" || { echo "FAIL: lambda did not dispatch"; exit 1; }
  echo
  echo "== GitHub stub received =="
  cat "$OUT_DIR/dispatches.jsonl"
  "$PY" - "$OUT_DIR/dispatches.jsonl" <<'PYEOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
assert len(rows) == 1, f"expected 1 dispatch, got {len(rows)}"
r = rows[0]
assert r["body"]["event_type"] == "model-shadow", r
assert r["body"]["client_payload"]["modality"] == "lung", r
assert r["auth_is_test_token"], "token not sent as Bearer test-token"
print("PASS: one model-shadow dispatch with the expected payload")
PYEOF
} 2>&1 | tee "$EVIDENCE"
