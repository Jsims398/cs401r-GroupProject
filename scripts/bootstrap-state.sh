#!/usr/bin/env bash
# bootstrap-state.sh
# One-time setup: creates the S3 bucket and DynamoDB table that hold Terraform
# remote state for AI for Life. Run before the first `terraform init` in
# infrastructure/environments/dev.
#
# Idempotent: every step checks for an existing resource first and reports
# [SKIP], so re-running is safe.
#
# Usage:   bash scripts/bootstrap-state.sh        (from the repo root)
# Needs:   AWS CLI v2 with credentials allowed to create S3 buckets and
#          DynamoDB tables in the target account.

set -euo pipefail

PROJECT="ai-for-life"
AWS_REGION="${AWS_DEFAULT_REGION:-us-east-2}"   # must match region in backend.tf.example
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
STATE_BUCKET="${PROJECT}-tfstate-${AWS_ACCOUNT_ID}"
LOCK_TABLE="${PROJECT}-tfstate-lock"
BACKEND_FILE="infrastructure/environments/dev/backend.tf"

echo "==> Bootstrap: Terraform remote state"
echo "    Account ID  : ${AWS_ACCOUNT_ID}"
echo "    Region      : ${AWS_REGION}"
echo "    State bucket: ${STATE_BUCKET}"
echo "    Lock table  : ${LOCK_TABLE}"
echo ""

# ── S3 state bucket ────────────────────────────────────────────────────────────
if aws s3api head-bucket --bucket "${STATE_BUCKET}" 2>/dev/null; then
  echo "[SKIP] S3 bucket already exists: ${STATE_BUCKET}"
else
  echo "[CREATE] S3 bucket: ${STATE_BUCKET}"
  if [ "${AWS_REGION}" = "us-east-1" ]; then
    aws s3api create-bucket \
      --bucket "${STATE_BUCKET}" \
      --region "${AWS_REGION}"
  else
    aws s3api create-bucket \
      --bucket "${STATE_BUCKET}" \
      --region "${AWS_REGION}" \
      --create-bucket-configuration LocationConstraint="${AWS_REGION}"
  fi
fi

echo "[SET] Versioning on state bucket"
aws s3api put-bucket-versioning \
  --bucket "${STATE_BUCKET}" \
  --versioning-configuration Status=Enabled

echo "[SET] Block public access on state bucket"
aws s3api put-public-access-block \
  --bucket "${STATE_BUCKET}" \
  --public-access-block-configuration \
    "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"

echo "[SET] Server-side encryption on state bucket"
aws s3api put-bucket-encryption \
  --bucket "${STATE_BUCKET}" \
  --server-side-encryption-configuration '{
    "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
  }'

# ── DynamoDB lock table ────────────────────────────────────────────────────────
if aws dynamodb describe-table --table-name "${LOCK_TABLE}" --region "${AWS_REGION}" >/dev/null 2>&1; then
  echo "[SKIP] DynamoDB table already exists: ${LOCK_TABLE}"
else
  echo "[CREATE] DynamoDB lock table: ${LOCK_TABLE}"
  aws dynamodb create-table \
    --table-name "${LOCK_TABLE}" \
    --attribute-definitions AttributeName=LockID,AttributeType=S \
    --key-schema AttributeName=LockID,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST \
    --region "${AWS_REGION}" >/dev/null

  echo "[WAIT] Waiting for table to become active..."
  aws dynamodb wait table-exists --table-name "${LOCK_TABLE}" --region "${AWS_REGION}"
fi

# ── Generate backend.tf from the example (gitignored; holds the account ID) ────
if [ ! -f "${BACKEND_FILE}" ] && [ -f "${BACKEND_FILE}.example" ]; then
  echo "[COPY] ${BACKEND_FILE}.example -> ${BACKEND_FILE}"
  cp "${BACKEND_FILE}.example" "${BACKEND_FILE}"
fi

if [ ! -f "${BACKEND_FILE}" ]; then
  echo "[WARN] ${BACKEND_FILE}.example not found — create it (Phase 1.5) and re-run."
else
  if grep -q "YOUR_ACCOUNT_ID" "${BACKEND_FILE}"; then
    echo "[PATCH] Writing account ID into ${BACKEND_FILE}"
    sed -i.bak "s/YOUR_ACCOUNT_ID/${AWS_ACCOUNT_ID}/g" "${BACKEND_FILE}"
    rm -f "${BACKEND_FILE}.bak"
  else
    echo "[SKIP] ${BACKEND_FILE} already has an account ID"
  fi

  # The example hardcodes us-east-1. The state bucket lives in ${AWS_REGION}, so the
  # backend must point at the same region or `terraform init` cannot find it.
  CURRENT_BACKEND_REGION=$(sed -n 's/^[[:space:]]*region[[:space:]]*=[[:space:]]*"\([a-z0-9-]*\)".*/\1/p' "${BACKEND_FILE}" | head -1)
  if [ -n "${CURRENT_BACKEND_REGION}" ] && [ "${CURRENT_BACKEND_REGION}" != "${AWS_REGION}" ]; then
    echo "[PATCH] backend region ${CURRENT_BACKEND_REGION} -> ${AWS_REGION}"
    sed -i.bak "s/region[[:space:]]*=[[:space:]]*\"${CURRENT_BACKEND_REGION}\"/region         = \"${AWS_REGION}\"/" "${BACKEND_FILE}"
    rm -f "${BACKEND_FILE}.bak"
  fi
fi

echo ""
echo "==> Bootstrap complete."
echo ""
echo "Next steps:"
echo "  1. cd infrastructure/environments/dev"
echo "  2. (optional) cp terraform.tfvars.example terraform.tfvars and adjust"
echo "  3. terraform init"
echo "  4. terraform plan"
echo "  5. terraform apply"
