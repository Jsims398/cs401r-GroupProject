#!/usr/bin/env bash
# stage-pretrained.sh
# Put the ImageNet weights that the ear and skin models start from into
#   s3://<artifacts bucket>/code/pretrained/
# so training jobs never download from the internet (docs/architecture.md §5 C3, §6.3).
#
# Usage (repo root):  bash scripts/stage-pretrained.sh [--dry-run]
# Needs: your own group-account credentials (the DataUploader role cannot write code/),
#        region us-east-2, and either ARTIFACTS_BUCKET set or terraform apply done in dev.
#
# The file is torchvision's MobileNetV3-Small IMAGENET1K_V1 checkpoint. torchvision names
# checkpoints <model>-<first 8 hex of sha256>.pth, so the name doubles as an integrity check.

set -euo pipefail

WEIGHTS="mobilenet_v3_small-047dcff4.pth"
URL="https://download.pytorch.org/models/${WEIGHTS}"
EXPECTED_PREFIX="047dcff4"
LOCAL="data/_downloads/pretrained/${WEIGHTS}"
DRY_RUN=""
[ "${1:-}" = "--dry-run" ] && DRY_RUN="--dryrun"

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region || true)}}"
if [ "${REGION}" != "us-east-2" ]; then
  echo "ERROR: region is '${REGION:-unset}'. The group account only allows us-east-2." >&2
  exit 1
fi
export AWS_REGION="${REGION}"

if [ -z "${ARTIFACTS_BUCKET:-}" ]; then
  ARTIFACTS_BUCKET=$(terraform -chdir=infrastructure/environments/dev output -raw artifacts_bucket_name 2>/dev/null) || {
    echo "ERROR: set ARTIFACTS_BUCKET, or run terraform apply in infrastructure/environments/dev first." >&2
    exit 1
  }
fi

mkdir -p "$(dirname "${LOCAL}")"
if [ ! -f "${LOCAL}" ]; then
  echo "[GET ] ${URL}"
  curl -fL --retry 8 --retry-all-errors --retry-delay 3 -o "${LOCAL}" "${URL}"
fi

actual=$(sha256sum "${LOCAL}" | cut -c1-64)
if [ "${actual:0:8}" != "${EXPECTED_PREFIX}" ]; then
  echo "[FAIL] sha256 ${actual} does not start with ${EXPECTED_PREFIX}; deleting the download." >&2
  rm -f "${LOCAL}"
  exit 1
fi
echo "[OK  ] sha256 ${actual}"

aws s3 cp "${LOCAL}" "s3://${ARTIFACTS_BUCKET}/code/pretrained/${WEIGHTS}" ${DRY_RUN} --only-show-errors \
  --metadata "sha256=${actual},source=${URL}"
echo "[DONE] s3://${ARTIFACTS_BUCKET}/code/pretrained/${WEIGHTS}"
