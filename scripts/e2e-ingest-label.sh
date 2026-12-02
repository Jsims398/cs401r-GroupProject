#!/usr/bin/env bash
# End-to-end check of the ingest + label API on LocalStack ONLY.
# Needs: LocalStack up and environments/local applied (make local-validate).
# Every AWS call goes to http://localhost:4566; the API key is never printed.
set -euo pipefail

ENV_DIR=infrastructure/environments/local
OUT_DIR=tests/e2e/.out
EVIDENCE=docs/evidence/ingest-label-e2e.txt
PY=.venv/bin/python; [ -x .venv/Scripts/python.exe ] && PY=.venv/Scripts/python.exe

tf_out() { terraform -chdir="$ENV_DIR" output -raw "$1"; }

API_ID=$(tf_out rest_api_id)
BUCKET=$(tf_out data_bucket_name)
SECRET=$(tf_out dispatch_token_secret_arn)
API_KEY=$(tf_out api_key_value)
export API_KEY
mkdir -p "$OUT_DIR"

awslocal secretsmanager put-secret-value --secret-id "$SECRET" --secret-string test-token >/dev/null 2>&1

"$PY" tests/e2e/github_stub.py 8765 &
STUB=$!
trap 'kill $STUB 2>/dev/null || true' EXIT
sleep 1

{
  echo "== AI for Life - ingest + label e2e (LocalStack) =="
  echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "thresholds: n_min=6 n_max=10 p_max=0.05 (environments/local)"
  echo
  "$PY" tests/e2e/ingest_label_e2e.py "$API_ID" "$BUCKET" "$OUT_DIR/dispatches.jsonl"
} 2>&1 | tee "$EVIDENCE"
exit "${PIPESTATUS[0]}"
