#!/usr/bin/env bash
# End-to-end check of the OTA shadow release on LocalStack ONLY: publish current + shadow,
# serve both through API Gateway, decide a trial from labels, promote, publish another shadow
# and retire it. Needs: LocalStack up and environments/local applied (make local-validate).
# Re-runnable: it first empties models/skin/ and all trial rows (LocalStack only).
# The API key and presigned URLs are never printed.
set -euo pipefail

ENV_DIR=infrastructure/environments/local
EVIDENCE=docs/evidence/shadow-ota-e2e.txt
SKIN_SRC="${SKIN_SRC:-../cs401r-android-app/app/src/main/assets/models/skin/current}"
# shellcheck source=scripts/e2e-localstack-env.sh
source scripts/e2e-localstack-env.sh
[ -d "$SKIN_SRC" ] || { echo "skin model source not found: $SKIN_SRC (set SKIN_SRC)"; exit 1; }

API_KEY=$(tf_out api_key_value)
export API_KEY
export E2E_API_ID=$(tf_out rest_api_id)
export E2E_ARTIFACTS_BUCKET=$(tf_out artifacts_bucket_name)
export E2E_TRIALS_TABLE=$(tf_out trials_table_name)
export E2E_TOPIC_ARN=$ALERT_TOPIC_ARN
export E2E_DIGEST_FUNCTION=$(tf_out trial_digest_function_name)
export E2E_SKIN_SRC=$SKIN_SRC
export E2E_BASH=$BASH
export ENV_DIR ARTIFACTS_BUCKET=$E2E_ARTIFACTS_BUCKET
export ADMIN_FUNCTION=$(tf_out model_admin_function_name)

{
  echo "== AI for Life - OTA shadow release e2e (LocalStack) =="
  echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "thresholds: n_min=6 n_max=10 p_max=0.05 (environments/local)"
  echo
  "$PY" tests/e2e/shadow_ota_e2e.py
} 2>&1 | tee "$EVIDENCE"
exit "${PIPESTATUS[0]}"
