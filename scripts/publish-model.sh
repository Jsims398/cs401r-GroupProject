#!/usr/bin/env bash
# publish-model.sh — publish a retrained model bundle and point the app at it.
#
#   publish-model.sh <modality> <source-dir|bundle.tar.bz2> [version]
#   publish-model.sh --rollback <modality> <version>
#
# Writes two things to the artifacts bucket:
#   models/<modality>/<version>/<modality>-<version>.tar.bz2   the bundle
#   models/<modality>/<version>/publish.json                   the publish record
#   models/<modality>/current.json                             the pointer the Lambda serves
#
# The bundle is hashed here, once, so the manifest endpoint never has to read the object
# to answer a request. Version defaults to today's UTC date (YYYY-MM-DD); a second publish
# on the same day gets 2026-12-04.2, .3, ...
#
# Needs: awscli v2, python3, tar with bzip2. Run from the repo root.
set -euo pipefail

MODALITIES="heart lung ear skin"
ENV_DIR="${ENV_DIR:-infrastructure/environments/dev}"
REGION="${AWS_REGION:-us-east-2}"

die() { echo "ERROR: $*" >&2; exit 1; }
now_ms() { python3 -c 'import time; print(int(time.time() * 1000))'; }
sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

check_modality() {
  case " $MODALITIES " in *" $1 "*) return 0 ;; esac
  die "modality must be one of: $MODALITIES (got '$1')"
}

bucket() {
  aws s3api head-bucket --bucket "$1" >/dev/null 2>&1 || die "bucket not reachable: $1"
  echo "$1"
}

# ── shared helpers ────────────────────────────────────────────────────────────
put() { aws s3 cp --region "$REGION" --only-show-errors "$1" "s3://$BUCKET/$2"; }
get() { aws s3 cp --region "$REGION" --only-show-errors "s3://$BUCKET/$1" "$2"; }
exists() { aws s3api head-object --region "$REGION" --bucket "$BUCKET" --key "$1" >/dev/null 2>&1; }

write_pointer() { # <modality> <version> <publishedAt>
  python3 - "$1" "$2" "$3" "$WORK" <<'PY'
import json, os, sys
modality, version, published_ms, work = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
record = json.load(open(os.path.join(work, "publish.json")))
pointer = {
    "modality": modality,
    "version": version,
    "publishedAt": published_ms,
    "specVersion": record["specVersion"],
    "sizeBytes": record["sizeBytes"],
    "sha256": record["sha256"],
    "bundle": record["bundle"],
    "files": record["files"],
}
json.dump(pointer, open(os.path.join(work, "current.json"), "w"), indent=2)
print(json.dumps(pointer, indent=2))
PY
}

BUCKET=$(bucket "$(terraform -chdir="$ENV_DIR" output -raw artifacts_bucket_name 2>/dev/null || echo "${ARTIFACTS_BUCKET:-}")")
[ -n "$BUCKET" ] || die "could not resolve the artifacts bucket (set ARTIFACTS_BUCKET)"
echo "bucket: $BUCKET   region: $REGION"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# ── rollback: re-point current.json at an already published version ───────────
if [ "${1:-}" = "--rollback" ]; then
  MODALITY="${2:?usage: --rollback <modality> <version>}"
  VERSION="${3:?usage: --rollback <modality> <version>}"
  check_modality "$MODALITY"
  KEY="models/$MODALITY/$VERSION/publish.json"
  exists "$KEY" || die "no publish record at s3://$BUCKET/$KEY — was $VERSION ever published?"
  get "$KEY" "$WORK/publish.json"
  echo "rolling $MODALITY back to $VERSION (publishedAt = now, so phones accept the downgrade)"
  write_pointer "$MODALITY" "$VERSION" "$(now_ms)"
  put "$WORK/current.json" "models/$MODALITY/current.json"
  echo "done. current.json now points at $VERSION"
  exit 0
fi

# ── publish ───────────────────────────────────────────────────────────────────
MODALITY="${1:?usage: publish-model.sh <modality> <source-dir|bundle.tar.bz2> [version]}"
SRC="${2:?usage: publish-model.sh <modality> <source-dir|bundle.tar.bz2> [version]}"
VERSION="${3:-$(date -u +%Y-%m-%d)}"
check_modality "$MODALITY"
[ -e "$SRC" ] || die "source not found: $SRC"

# Bump the revision if this date already has a publish.
BASE_VERSION="$VERSION"
REV=1
while exists "models/$MODALITY/$VERSION/publish.json"; do
  REV=$((REV + 1))
  VERSION="$BASE_VERSION.$REV"
done
[ "$VERSION" = "$BASE_VERSION" ] || echo "version $BASE_VERSION already published; using $VERSION"

BUNDLE="$MODALITY-$VERSION.tar.bz2"

if [ -d "$SRC" ]; then
  echo "packing $SRC -> $BUNDLE"
  # Enumerate names instead of using ".", which would add a bogus "." entry to the
  # archive and make the bundle contents differ from manifest.files.
  mapfile -t FILEARR < <(cd "$SRC" && ls -1 | grep -v '/$' | sort)
  [ "${#FILEARR[@]}" -gt 0 ] || die "source directory is empty: $SRC"
  ( cd "$SRC" && tar -cjf "$WORK/$BUNDLE" --no-recursion -- "${FILEARR[@]}" )
  FILES=$(printf '%s\n' "${FILEARR[@]}")
  SPEC=$(ls -1 "$SRC"/*_spec.json 2>/dev/null | head -1 || true)
  [ -n "$SPEC" ] || die "no *_spec.json in $SRC"
  SPEC_PATH="$SPEC"
elif [ -f "$SRC" ]; then
  case "$SRC" in *.tar.bz2|*.tbz2) ;; *) die "file source must be a .tar.bz2" ;; esac
  cp "$SRC" "$WORK/$BUNDLE"
  FILES=$(tar -tjf "$SRC" | sed 's|^\./||' | grep -v '/$' | grep -v '^\.$' | grep -v '^$' | sort)
  SPEC=$(echo "$FILES" | grep '_spec.json$' | head -1 || true)
  [ -n "$SPEC" ] || die "bundle has no *_spec.json"
  tar -xjf "$SRC" -C "$WORK" "$SPEC" 2>/dev/null || tar -xjf "$SRC" -C "$WORK" "./$SPEC"
  SPEC_PATH="$WORK/$(basename "$SPEC")"
else
  die "source must be a directory or a .tar.bz2"
fi

# Fail loudly here rather than shipping a bundle whose contents disagree with the pointer.
LISTED=$(tar -tjf "$WORK/$BUNDLE" | sed 's|^\./||' | grep -v '/$' | grep -v '^\.$' | grep -v '^$' | sort)
[ "$LISTED" = "$FILES" ] || die "archive contents do not match the file list:
--- archive ---
$LISTED
--- expected ---
$FILES"

SIZE=$(wc -c < "$WORK/$BUNDLE" | tr -d ' ')
SHA=$(sha256_of "$WORK/$BUNDLE")
SPEC_VERSION=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$SPEC_PATH")

python3 - "$MODALITY" "$VERSION" "$BUNDLE" "$SIZE" "$SHA" "$SPEC_VERSION" "$FILES" "$WORK" <<'PY'
import json, os, sys
modality, version, bundle, size, sha, spec_version, files, work = sys.argv[1:9]
record = {
    "modality": modality,
    "version": version,
    "bundle": bundle,
    "sizeBytes": int(size),
    "sha256": sha,
    "specVersion": spec_version,
    "files": [f for f in files.split() if f],
}
json.dump(record, open(os.path.join(work, "publish.json"), "w"), indent=2)
PY

echo "bundle   : $BUNDLE  ($SIZE bytes)"
echo "sha256   : $SHA"
echo "spec     : specVersion=$SPEC_VERSION"
echo "files    : $(echo "$FILES" | tr '\n' ' ')"

put "$WORK/$BUNDLE" "models/$MODALITY/$VERSION/$BUNDLE"
put "$WORK/publish.json" "models/$MODALITY/$VERSION/publish.json"
write_pointer "$MODALITY" "$VERSION" "$(now_ms)" >/dev/null
put "$WORK/current.json" "models/$MODALITY/current.json"

echo
echo "published $MODALITY $VERSION"
echo "  s3://$BUCKET/models/$MODALITY/$VERSION/$BUNDLE"
echo "  s3://$BUCKET/models/$MODALITY/current.json  (pointer)"
