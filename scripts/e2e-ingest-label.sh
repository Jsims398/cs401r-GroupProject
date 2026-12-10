#!/usr/bin/env bash
# End-to-end check of the ingest + label API on LocalStack ONLY.
# Needs: LocalStack up and environments/local applied (make local-validate).
# Every AWS call goes to http://localhost:4566; the API key is never printed.
# The promote alert is read from SQS queue e2e-alerts, subscribed to the alert SNS topic.
set -euo pipefail

ENV_DIR=infrastructure/environments/local
EVIDENCE=docs/evidence/ingest-label-e2e.txt
# shellcheck source=scripts/e2e-localstack-env.sh
source scripts/e2e-localstack-env.sh

API_ID=$(tf_out rest_api_id)
BUCKET=$(tf_out data_bucket_name)
API_KEY=$(tf_out api_key_value)
export API_KEY

{
  echo "== AI for Life - ingest + label e2e (LocalStack) =="
  echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "thresholds: n_min=6 n_max=10 p_max=0.05 (environments/local)"
  echo
  "$PY" tests/e2e/ingest_label_e2e.py "$API_ID" "$BUCKET" "$ALERT_TOPIC_ARN"
} 2>&1 | tee "$EVIDENCE"
exit "${PIPESTATUS[0]}"
