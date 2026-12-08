#!/usr/bin/env bash
# upload-datasets.sh
# Upload staged datasets from data/<source>/ to
#   s3://<data bucket>/datasets/<modality>/<source>/
# with a _manifest.json that records the dataset version (docs/architecture.md §4.2).
#
# Usage (repo root, Git Bash or WSL):
#   python scripts/fetch_public_datasets.py          # stage the data first
#   bash scripts/upload-datasets.sh --dry-run        # show what would be uploaded
#   bash scripts/upload-datasets.sh                  # upload every staged source
#   bash scripts/upload-datasets.sh icbhi_2017       # upload one source
#
# Needs: AWS credentials for the group account in us-east-2 (ideally the DataUploader role,
#        which may write only datasets/, app-uploads/ and models/baseline/), and either
#        DATA_BUCKET set or `terraform apply` done in infrastructure/environments/dev.
#
# Raw datasets are never modified in S3: this script never deletes objects. The manifest is
# uploaded last, so a source with a _manifest.json in S3 is a complete upload. If a source's
# files changed locally, upload it under a new source name instead (design §4.2).

set -euo pipefail

DATA_DIR="${DATA_DIR:-data}"
DRY_RUN=""
SOURCES=()
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN="--dryrun" ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) SOURCES+=("$arg") ;;
  esac
done

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$(aws configure get region || true)}}"
if [ "${REGION}" != "us-east-2" ]; then
  echo "ERROR: region is '${REGION:-unset}'. The group account only allows us-east-2." >&2
  echo "       export AWS_REGION=us-east-2 (or set it on your profile) and retry." >&2
  exit 1
fi
export AWS_REGION="${REGION}"

if [ -z "${DATA_BUCKET:-}" ]; then
  DATA_BUCKET=$(terraform -chdir=infrastructure/environments/dev output -raw data_bucket_name 2>/dev/null) || {
    echo "ERROR: set DATA_BUCKET, or run terraform apply in infrastructure/environments/dev first." >&2
    exit 1
  }
fi
CALLER=$(aws sts get-caller-identity --query Arn --output text)

if [ ${#SOURCES[@]} -eq 0 ]; then
  for d in "${DATA_DIR}"/*/; do
    name=$(basename "$d")
    [ -f "${DATA_DIR}/${name}/_source.json" ] && SOURCES+=("$name")
  done
fi
if [ ${#SOURCES[@]} -eq 0 ]; then
  echo "Nothing staged in ${DATA_DIR}/. Run: python scripts/fetch_public_datasets.py" >&2
  exit 1
fi

echo "==> Upload datasets"
echo "    Bucket : s3://${DATA_BUCKET}/datasets/"
echo "    Caller : ${CALLER}"
echo "    Sources: ${SOURCES[*]}"
[ -n "${DRY_RUN}" ] && echo "    (dry run: nothing is written)"
echo ""

for src in "${SOURCES[@]}"; do
  dir="${DATA_DIR}/${src}"
  if [ ! -f "${dir}/_source.json" ]; then
    echo "[SKIP] ${src}: not staged (no ${dir}/_source.json)"
    continue
  fi
  modality=$(python -c "import json,sys; print(json.load(open(sys.argv[1]))['modality'])" "${dir}/_source.json")
  dest="s3://${DATA_BUCKET}/datasets/${modality}/${src}"

  if [ -z "${DRY_RUN}" ] && aws s3api head-object --bucket "${DATA_BUCKET}" \
        --key "datasets/${modality}/${src}/_manifest.json" >/dev/null 2>&1; then
    echo "[SKIP] ${src}: ${dest}/_manifest.json already exists (complete upload)"
    continue
  fi

  echo "[HASH] ${src}"
  python ml/datasets/manifest.py build "${dir}" --uploaded-by "${CALLER}"
  count=$(python -c "import json,sys; print(json.load(open(sys.argv[1]))['file_count'])" "${dir}/_manifest.json")

  echo "[SYNC] ${src} -> ${dest}/"
  aws s3 sync "${dir}/" "${dest}/" ${DRY_RUN} --only-show-errors \
    --exclude "_manifest.json" --exclude "*.npz" --exclude "*.part"

  if [ -n "${DRY_RUN}" ]; then
    echo "[DRY ] ${src}: would upload ${count} data files, then _manifest.json"
    continue
  fi

  # Every data file must be there before the manifest marks the upload complete.
  remote=$(aws s3 ls "${dest}/" --recursive | awk '{print $4}' \
           | grep -v -E '/(_manifest|_source)\.json$' | wc -l | tr -d ' ')
  if [ "${remote}" != "${count}" ]; then
    echo "[FAIL] ${src}: ${remote} objects in S3, manifest lists ${count}. Not writing the manifest." >&2
    exit 1
  fi
  aws s3 cp "${dir}/_manifest.json" "${dest}/_manifest.json" --only-show-errors
  echo "[DONE] ${src}: ${count} files"
done

echo ""
echo "==> Done. Check: aws s3 ls s3://${DATA_BUCKET}/datasets/ --recursive --summarize | tail -2"
