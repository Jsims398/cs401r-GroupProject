#!/usr/bin/env bash
# verify-api.sh — prove the ingest + model endpoints and an API key actually work.
#
#   scripts/verify-api.sh <base-url> <api-key>
#   BASE=... KEY=... scripts/verify-api.sh
#
# Exercises exactly the calls the Android app makes: POST only, x-api-key header,
# no redirects. Needs only bash + curl + sha256sum (or shasum). The key is never printed.
set -uo pipefail

BASE="${1:-${BASE:-}}"
KEY="${2:-${KEY:-}}"
[ -n "$BASE" ] && [ -n "$KEY" ] || { echo "usage: $0 <base-url> <api-key>" >&2; exit 2; }
BASE="${BASE%/}/"   # the app always appends to a base ending in "/"
command -v curl >/dev/null || { echo "curl is required" >&2; exit 2; }

PASS=0; FAIL=0
ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS+1)); }
bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL+1)); }
note() { printf '        %s\n' "$1"; }

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}
# Minimal JSON field readers: the API returns compact JSON, so no jq dependency.
jstr() { printf '%s' "$1" | grep -o "\"$2\"[[:space:]]*:[[:space:]]*\"[^\"]*\"" | head -1 | sed 's/.*:[[:space:]]*"//; s/"$//'; }
jnum() { printf '%s' "$1" | grep -o "\"$2\"[[:space:]]*:[[:space:]]*[0-9][0-9]*" | head -1 | sed 's/.*:[[:space:]]*//'; }
jarr() { printf '%s' "$1" | sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\[\([^]]*\)\].*/\1/p" | tr -d '"' | tr ',' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//'; }
post() { # post <path> <body> [key]  -> body in $RESP, status in $CODE
  local path="$1" body="$2" key="${3-$KEY}"
  local args=(-sS -X POST "${BASE}${path}" -H 'Content-Type: application/json; charset=utf-8' -d "$body" -w '\n%{http_code}')
  [ -n "$key" ] && args+=(-H "x-api-key: $key")
  local out; out=$(curl "${args[@]}" 2>&1)
  CODE=$(printf '%s' "$out" | tail -1)
  RESP=$(printf '%s' "$out" | sed '$d')
}

echo
echo "base: $BASE"
echo "key : ${KEY:0:4}…${KEY: -2}  (${#KEY} chars)"
echo

echo "1. Auth is enforced"
post "models/heart/latest" '{}' ""
[ "$CODE" = "403" ] && ok "no api key -> 403" || bad "no api key -> $CODE (expected 403)"
post "models/heart/latest" '{}' "definitely-not-the-key"
[ "$CODE" = "403" ] && ok "wrong api key -> 403" || bad "wrong api key -> $CODE (expected 403)"
echo

echo "2. Model manifests (POST /models/{modality}/latest)"
SPEC_MOD=""
for m in heart lung ear skin; do
  post "models/$m/latest" '{}'
  if [ "$CODE" != "200" ]; then bad "$m -> $CODE ${RESP:0:60}"; continue; fi
  v=$(jstr "$RESP" version); s=$(jnum "$RESP" sizeBytes); sv=$(jstr "$RESP" specVersion)
  u=$(jstr "$RESP" url); ea=$(jnum "$RESP" expiresAt)
  [ -n "$v" ] && [ -n "$s" ] && [ -n "$u" ] && ok "$m -> 200  version=$v specVersion=$sv ${s}B" \
    || bad "$m -> 200 but a field is missing"
  case "$u" in
    https://*".s3."*".amazonaws.com/"*) : ;;
    *) bad "$m: url is not the regional bucket endpoint ($u)" ;;
  esac
  [ -n "$ea" ] && [ "$ea" -gt "$(($(date +%s)*1000))" ] && : || bad "$m: expiresAt is not in the future"
  [ "$m" = "heart" ] && SPEC_MOD=heart
done
echo

echo "3. A wrong modality is rejected, not served"
post "models/spleen/latest" '{}'
[ "$CODE" = "400" ] && ok "spleen -> 400" || bad "spleen -> $CODE (expected 400)"
echo

echo "4. Upload target can be minted"
EXAM="verify-$(date +%s)"
BODY="{\"examId\":\"$EXAM\",\"metadata\":{\"modality\":\"heart\"},\"files\":[{\"name\":\"verify.wav\",\"contentType\":\"audio/wav\",\"sizeBytes\":44}]}"
post "uploads" "$BODY"
if [ "$CODE" = "200" ]; then
  ok "uploads -> 200"
  KEYOBJ=$(jstr "$RESP" key); SUR=$(jstr "$RESP" url)
  case "$KEYOBJ" in
    app-uploads/raw/heart/"$EXAM"/verify.wav) ok "presigned S3 key is app-uploads/raw/heart/$EXAM/verify.wav" ;;
    *) bad "unexpected S3 key: $KEYOBJ" ;;
  esac
  case "$SUR" in
    https://*".s3."*".amazonaws.com/"*) ok "presigned url is the regional endpoint" ;;
    *) bad "presigned url is not regional: $SUR" ;;
  esac

  # The API writes metadata.json server-side, so this check leaves an object behind.
  # Remove it when we happen to hold AWS credentials; otherwise say how to remove it.
  BUCKET=$(printf '%s' "$SUR" | sed -n 's|https://\([^.]*\)\.s3\..*|\1|p')
  OBJ="s3://${BUCKET}/${KEYOBJ}"
  if [ -n "$BUCKET" ] && command -v aws >/dev/null 2>&1 && aws sts get-caller-identity >/dev/null 2>&1; then
    aws s3 rm "$OBJ" --region "${AWS_REGION:-us-east-2}" >/dev/null 2>&1 \
      && ok "cleaned up the test object" || bad "could not remove $OBJ"
  else
    note "NOTE: this created $OBJ"
    note "      remove it with: aws s3 rm $OBJ --region ${AWS_REGION:-us-east-2}"
  fi
else
  bad "uploads -> $CODE ${RESP:0:80}"
fi
echo

echo "5. Bundle downloads and matches its manifest"
post "models/heart/latest" '{}'
DL=$(mktemp)
curl -sS -o "$DL" "$(jstr "$RESP" url)" || bad "download failed"
GOT=$(sha256_of "$DL"); WANT=$(jstr "$RESP" sha256)
WANTSIZE=$(jnum "$RESP" sizeBytes); GOTSIZE=$(wc -c < "$DL" | tr -d ' ')
[ "$GOTSIZE" = "$WANTSIZE" ] && ok "size matches ($GOTSIZE bytes)" || bad "size $GOTSIZE != manifest $WANTSIZE"
[ "$GOT" = "$WANT" ] && ok "sha256 matches (${GOT:0:16}…)" || bad "sha256 mismatch: got $GOT want $WANT"
if tar -tjf "$DL" >/dev/null 2>&1; then
  ok "bundle is a valid tar.bz2"
  LISTED=$(tar -tjf "$DL" | sed 's|^\./||' | grep -v '/$' | grep -v '^\.$' | sort | tr '\n' ' ')
  EXPECTED=$(jarr "$RESP" files | grep -v '^$' | sort | tr '\n' ' ')
  [ "$LISTED" = "$EXPECTED" ] && ok "archive contents match manifest.files" \
    || { bad "contents differ"; note "archive : $LISTED"; note "manifest: $EXPECTED"; }
else
  bad "bundle is not a readable tar.bz2"
fi
rm -f "$DL"
echo

if [ "$FAIL" -eq 0 ]; then
  printf '\033[32mALL %d CHECKS PASSED\033[0m — endpoint and key are good.\n\n' "$PASS"
else
  printf '\033[31m%d passed, %d FAILED\033[0m\n\n' "$PASS" "$FAIL"
fi
exit $([ "$FAIL" -eq 0 ] && echo 0 || echo 1)
