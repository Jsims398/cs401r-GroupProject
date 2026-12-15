#!/usr/bin/env bash
# verify-api.sh — post-deploy smoke + contract test of the app API.
#
#   scripts/verify-api.sh [--with-label] [--cleanup] [--out FILE] <base-url> <api-key>
#   BASE=... KEY=... scripts/verify-api.sh [flags]
#
# Exercises exactly the calls the Android app makes (POST only, x-api-key header, no redirects)
# and checks every route against its contract:
#   docs/api/label-api.md, cs401r-android-app/docs/api/ingest-api.md and model-distribution-api.md
#
#   route                          valid  no/wrong key  bad body  oversized  bad modality  missing
#   POST uploads                   200    403           400       413        400           -
#   POST uploads/{examId}/complete 200    403           400 (id)  -          -             404
#   POST exams/{examId}/label      200*   403           400       -          400           409*
#   POST models/{modality}/latest  200    403           400       -          400           404 (slot)
#
# Safety (dev holds real training data and live shadow trials):
#   * Exam IDs start with "smoketest-". Upload exams have no input file, so retraining skips
#     them (services/retrain/feedback.py needs _complete AND an input file).
#   * Label checks are rejections only (400/403); they fail validation before anything is stored.
#   * --with-label adds ONE valid label (*): fixed exam ID, fixed body, synthetic model version
#     "smoketest-1", NO shadow, so no trial row is touched. Re-runs are duplicates (200,
#     counted=false). Its exam is never uploaded, so retraining skips it (exam_incomplete).
#     It also checks that a changed label for the same exam is refused with 409 (no write).
#   * Requests are paced under the usage plan (5 req/s per key).
#   * --cleanup deletes this run's smoketest upload objects with the AWS CLI (needs credentials
#     for the data bucket); without it the script prints the command.
#
# Needs only bash + curl + sha256sum (or shasum). The key is never printed.
set -uo pipefail

WITH_LABEL=0; CLEANUP=0; OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --with-label) WITH_LABEL=1; shift ;;
    --cleanup) CLEANUP=1; shift ;;
    --out) OUT="$2"; shift 2 ;;
    -h|--help) sed -n '2,32p' "$0"; exit 0 ;;
    --*) echo "unknown flag $1" >&2; exit 2 ;;
    *) break ;;
  esac
done

BASE="${1:-${BASE:-}}"
KEY="${2:-${KEY:-}}"
[ -n "$BASE" ] && [ -n "$KEY" ] || { echo "usage: $0 [--with-label] [--cleanup] [--out FILE] <base-url> <api-key>" >&2; exit 2; }
BASE="${BASE%/}/"   # the app always appends to a base ending in "/"
command -v curl >/dev/null || { echo "curl is required" >&2; exit 2; }
PACE="${PACE:-0.25}"   # seconds between requests: 4 req/s, under the 5 req/s usage plan
REGION="${AWS_REGION:-us-east-2}"
# Presigned URLs must use the regional bucket endpoint (the app pins it). Overridable only so
# tests/e2e/api_stub.py can run this script against a local moto server.
S3_URL_PATTERN="${S3_URL_PATTERN:-https://*.s3.*.amazonaws.com/*}"

if [ -n "$OUT" ]; then
  mkdir -p "$(dirname "$OUT")"
  # Evidence file without colour codes; the terminal keeps them.
  exec > >(tee >(sed 's/\x1b\[[0-9;]*m//g' > "$OUT")) 2>&1
fi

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
jbool() { printf '%s' "$1" | grep -o "\"$2\"[[:space:]]*:[[:space:]]*\(true\|false\)" | head -1 | sed 's/.*:[[:space:]]*//'; }
jarr() { printf '%s' "$1" | sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\[\([^]]*\)\].*/\1/p" | tr -d '"' | tr ',' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//'; }

post() { # post <path> <body> [key]  -> body in $RESP, status in $CODE
  local path="$1" body="$2" key="${3-$KEY}"
  local args=(-sS -X POST "${BASE}${path}" -H 'Content-Type: application/json; charset=utf-8' --data-binary "$body" -w '\n%{http_code}')
  [ -n "$key" ] && args+=(-H "x-api-key: $key")
  sleep "$PACE"
  local out; out=$(curl "${args[@]}" 2>&1)
  CODE=$(printf '%s' "$out" | tail -1)
  RESP=$(printf '%s' "$out" | sed '$d')
}

# expect <status> <label> <path> <body> [key]: one request, PASS when the status matches.
# 4xx answers from the Lambdas must carry {"error": "..."}; API Gateway's own 403 has "message".
expect() {
  local want="$1" label="$2"; shift 2
  post "$@"
  if [ "$CODE" != "$want" ]; then
    bad "$label -> $CODE (expected $want) ${RESP:0:80}"; return 1
  fi
  case "$want" in
    400|404|409|413)
      if [ -n "$(jstr "$RESP" error)" ]; then ok "$label -> $want"
      else bad "$label -> $want but no \"error\" field: ${RESP:0:80}"; return 1; fi ;;
    *) ok "$label -> $want" ;;
  esac
}

RUN="smoketest-$(date +%s)"
CREATED=()   # S3 prefixes this run wrote through the API

echo
echo "== AI for Life — API smoke + contract test =="
echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "base: $BASE"
echo "key : (${#KEY} chars, not shown)"
echo "run : $RUN   with-label=$WITH_LABEL"
echo

# ---------------------------------------------------------------------------------------------
echo "1. Auth is enforced on every route (API Gateway, before any Lambda runs)"
LABEL_OK='{"modality":"ear","truthLabel":"Normal","truthSource":"review","reviewerId":"smoketest","labeledAtMs":1796047509000,"modelVersion":"smoketest-1","current":{"label":"Normal"}}'
for route in "models/heart/latest|{}" "uploads|{}" "uploads/$RUN-a/complete|{}" "exams/$RUN-a/label|$LABEL_OK"; do
  path="${route%%|*}"; body="${route#*|}"
  expect 403 "no key    POST $path" "$path" "$body" ""
  expect 403 "wrong key POST $path" "$path" "$body" "definitely-not-the-key"
done
echo

# ---------------------------------------------------------------------------------------------
echo "2. POST models/{modality}/latest"
for m in heart lung ear skin; do
  post "models/$m/latest" '{}'
  if [ "$CODE" != "200" ]; then bad "$m current -> $CODE ${RESP:0:60}"; continue; fi
  v=$(jstr "$RESP" version); s=$(jnum "$RESP" sizeBytes); sv=$(jstr "$RESP" specVersion)
  u=$(jstr "$RESP" url); ea=$(jnum "$RESP" expiresAt); sl=$(jstr "$RESP" slot)
  [ -n "$v" ] && [ -n "$s" ] && [ -n "$u" ] && [ "$sl" = "current" ] \
    && ok "$m current -> 200  version=$v specVersion=$sv ${s}B" \
    || bad "$m current -> 200 but a field is missing or slot != current"
  # shellcheck disable=SC2254
  case "$u" in
    $S3_URL_PATTERN) : ;;
    *) bad "$m: url is not the regional bucket endpoint" ;;
  esac
  [ -n "$ea" ] && [ "$ea" -gt "$(($(date +%s)*1000))" ] || bad "$m: expiresAt is not in the future"
done
post "models/heart/latest" '{"slot":"current"}'
[ "$CODE" = "200" ] && [ "$(jstr "$RESP" slot)" = "current" ] && ok '{"slot":"current"} -> 200 slot=current' \
  || bad "{\"slot\":\"current\"} -> $CODE"
post "models/heart/latest" ''
[ "$CODE" = "200" ] && ok "empty body -> 200 (defaults to current)" || bad "empty body -> $CODE (expected 200)"

# Shadow slot: 200 with a manifest while a trial runs, else 404. At least one empty slot is
# needed to prove the 404 path; dev normally has a shadow for at most one modality.
SAW404=0
for m in heart lung ear skin; do
  post "models/$m/latest" '{"slot":"shadow"}'
  case "$CODE" in
    200) [ "$(jstr "$RESP" slot)" = "shadow" ] && [ -n "$(jstr "$RESP" version)" ] \
           && ok "$m shadow -> 200 version=$(jstr "$RESP" version)" || bad "$m shadow -> 200 but bad manifest" ;;
    404) [ -n "$(jstr "$RESP" error)" ] && { ok "$m shadow -> 404 (empty slot): $(jstr "$RESP" error)"; SAW404=1; } \
           || bad "$m shadow -> 404 without error field" ;;
    *)   bad "$m shadow -> $CODE (expected 200 or 404)" ;;
  esac
done
[ "$SAW404" = 1 ] || note "every shadow slot is filled, so the empty-slot 404 was not exercised"

expect 400 'unknown modality "spleen"'        "models/spleen/latest" '{}'
expect 400 'modality is case-sensitive "Heart"' "models/Heart/latest" '{}'
expect 400 'bad slot "canary"'                "models/heart/latest" '{"slot":"canary"}'
expect 400 'slot not a string'                "models/heart/latest" '{"slot":5}'
expect 400 'body not JSON'                    "models/heart/latest" 'not json'
expect 400 'body a JSON array'                "models/heart/latest" '[]'
echo

# ---------------------------------------------------------------------------------------------
echo "3. POST uploads"
EXAM="$RUN-up"
BODY="{\"examId\":\"$EXAM\",\"metadata\":{\"modality\":\"heart\",\"source\":\"smoketest\"},\"files\":[{\"name\":\"smoke.wav\",\"contentType\":\"audio/wav\",\"sizeBytes\":44}]}"
post "uploads" "$BODY"
if [ "$CODE" = "200" ]; then
  CREATED+=("app-uploads/raw/heart/$EXAM/")
  ok "valid upload -> 200"
  [ "$(jstr "$RESP" examId)" = "$EXAM" ] && ok "response echoes examId" || bad "response examId differs"
  KEYOBJ=$(jstr "$RESP" key); SUR=$(jstr "$RESP" url)
  [ "$KEYOBJ" = "app-uploads/raw/heart/$EXAM/smoke.wav" ] \
    && ok "presigned key is app-uploads/raw/heart/$EXAM/smoke.wav" || bad "unexpected S3 key: $KEYOBJ"
  # shellcheck disable=SC2254
  case "$SUR" in
    $S3_URL_PATTERN) ok "presigned url is the regional endpoint" ;;
    *) bad "presigned url is not regional" ;;
  esac
  BUCKET=$(printf '%s' "$SUR" | sed -n 's|https://\([^.]*\)\.s3\..*|\1|p')
  BUCKET="${BUCKET:-${STUB_BUCKET:-}}"
else
  bad "valid upload -> $CODE ${RESP:0:80}"; BUCKET=""
fi
# No files is valid too (the app creates the exam first); k6 uses this shape.
post "uploads" "{\"examId\":\"$RUN-nf\",\"metadata\":{\"modality\":\"lung\"},\"files\":[]}"
[ "$CODE" = "200" ] && { ok "upload with no files -> 200"; CREATED+=("app-uploads/raw/lung/$RUN-nf/"); } \
  || bad "upload with no files -> $CODE"

f() { printf '{"name":"%s","contentType":"audio/wav","sizeBytes":%s}' "$1" "$2"; }
expect 413 "declared file over 25 MiB (26214401 B)" "uploads" \
  "{\"examId\":\"$RUN-big\",\"metadata\":{\"modality\":\"heart\"},\"files\":[$(f big.wav 26214401)]}"
expect 400 "unknown modality"            "uploads" "{\"examId\":\"$RUN-mod\",\"metadata\":{\"modality\":\"spleen\"},\"files\":[]}"
expect 400 "missing metadata"            "uploads" "{\"examId\":\"$RUN-md\",\"files\":[]}"
expect 400 "examId too short"            "uploads" '{"examId":"short","metadata":{"modality":"heart"},"files":[]}'
expect 400 "examId with a slash"         "uploads" '{"examId":"smoketest/../../x","metadata":{"modality":"heart"},"files":[]}'
expect 400 "files not a list"            "uploads" "{\"examId\":\"$RUN-fl\",\"metadata\":{\"modality\":\"heart\"},\"files\":{}}"
expect 400 "file name with .."           "uploads" "{\"examId\":\"$RUN-dd\",\"metadata\":{\"modality\":\"heart\"},\"files\":[$(f ..a.wav 10)]}"
expect 400 "sizeBytes 0"                 "uploads" "{\"examId\":\"$RUN-z\",\"metadata\":{\"modality\":\"heart\"},\"files\":[$(f a.wav 0)]}"
expect 400 "duplicate file names"        "uploads" "{\"examId\":\"$RUN-dup\",\"metadata\":{\"modality\":\"heart\"},\"files\":[$(f a.wav 10),$(f a.wav 10)]}"
ELEVEN=$(for i in $(seq 1 11); do f "f$i.wav" 10; [ "$i" -lt 11 ] && printf ','; done)
expect 400 "11 files (limit 10)"         "uploads" "{\"examId\":\"$RUN-11\",\"metadata\":{\"modality\":\"heart\"},\"files\":[$ELEVEN]}"
expect 400 "body not JSON"               "uploads" '{"examId":'
echo

# ---------------------------------------------------------------------------------------------
echo "4. POST uploads/{examId}/complete"
if [ -n "$BUCKET" ]; then
  post "uploads/$EXAM/complete" '{}'
  [ "$CODE" = "200" ] && [ "$(jstr "$RESP" status)" = "complete" ] \
    && ok "complete existing exam -> 200 status=complete" || bad "complete existing exam -> $CODE ${RESP:0:80}"
  post "uploads/$EXAM/complete" '{}'
  [ "$CODE" = "200" ] && ok "complete again -> 200 (idempotent)" || bad "complete again -> $CODE"
fi
expect 404 "exam never uploaded"  "uploads/$RUN-none/complete" '{}'
expect 400 "examId too short"     "uploads/short/complete" '{}'
expect 400 "examId bad characters" "uploads/smoketest_bad_id/complete" '{}'
echo

# ---------------------------------------------------------------------------------------------
echo "5. POST exams/{examId}/label — rejections (fail validation before anything is stored)"
L="exams/$RUN-lbl/label"
lbl() { # lbl <json fragment overriding a valid ear label>
  printf '{"modality":"ear","truthLabel":"Normal","truthSource":"review","reviewerId":"smoketest","labeledAtMs":1796047509000,"modelVersion":"smoketest-1","current":{"label":"Normal"}%s}' "$1"
}
expect 400 "unknown modality"                "$L" "$(lbl '' | sed 's/"modality":"ear"/"modality":"spleen"/')"
expect 400 "truthLabel not in modality"      "$L" "$(lbl '' | sed 's/"truthLabel":"Normal"/"truthLabel":"MEL"/')"
expect 400 "truthLabel wrong case"           "$L" "$(lbl '' | sed 's/"truthLabel":"Normal"/"truthLabel":"normal"/')"
expect 400 "truthSource unknown"             "$L" "$(lbl '' | sed 's/"truthSource":"review"/"truthSource":"guess"/')"
expect 400 "reviewerId with bad characters"  "$L" "$(lbl '' | sed 's/"reviewerId":"smoketest"/"reviewerId":"a\/b"/')"
expect 400 "labeledAtMs negative"            "$L" "$(lbl '' | sed 's/"labeledAtMs":1796047509000/"labeledAtMs":-1/')"
expect 400 "labeledAtMs a string"            "$L" "$(lbl '' | sed 's/"labeledAtMs":1796047509000/"labeledAtMs":"1"/')"
expect 400 "modelVersion with a space"       "$L" "$(lbl '' | sed 's/"modelVersion":"smoketest-1"/"modelVersion":"smoke test"/')"
expect 400 "current.label not_listed"        "$L" "$(lbl '' | sed 's/"current":{"label":"Normal"}/"current":{"label":"not_listed"}/')"
expect 400 "current missing"                 "$L" "$(lbl '' | sed 's/,"current":{"label":"Normal"}//')"
expect 400 "shadow without shadowModelVersion" "$L" "$(lbl ',"shadow":{"label":"Normal"}')"
expect 400 "shadowModelVersion without shadow" "$L" "$(lbl ',"shadowModelVersion":"smoketest-2"')"
expect 400 "examId too short"                "exams/short/label" "$(lbl '')"
expect 400 "body not JSON"                   "$L" 'nope'
expect 400 "body a JSON string"              "$L" '"x"'
echo

if [ "$WITH_LABEL" = 1 ]; then
  echo "6. POST exams/{examId}/label — one valid label (no shadow, synthetic version)"
  FIXED="smoketest-label-0001"   # fixed: every run after the first is a duplicate
  post "exams/$FIXED/label" "$(lbl '')"
  if [ "$CODE" = "200" ]; then
    c=$(jbool "$RESP" counted); d=$(jstr "$RESP" decision)
    [ "$c" = "false" ] && [ "$d" = "open" ] \
      && ok "valid label -> 200 counted=false decision=open (no shadow, no trial)" \
      || bad "valid label -> 200 but counted=$c decision=$d (expected false/open)"
  else
    bad "valid label -> $CODE ${RESP:0:80}"
  fi
  expect 200 "same label again (safe retry)" "exams/$FIXED/label" "$(lbl '')"
  expect 409 "changed truthLabel on a labelled exam" "exams/$FIXED/label" \
    "$(lbl '' | sed 's/"truthLabel":"Normal"/"truthLabel":"AOM"/')"
  echo
else
  echo "6. Valid label skipped (pass --with-label to send one synthetic, no-shadow label)"
  echo
fi

# ---------------------------------------------------------------------------------------------
echo "7. Bundle download matches its manifest (what the phone verifies)"
post "models/heart/latest" '{}'
DL=$(mktemp)
if curl -sS -o "$DL" "$(jstr "$RESP" url)"; then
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
else
  bad "download failed"
fi
rm -f "$DL"
echo

# ---------------------------------------------------------------------------------------------
echo "8. Test data this run wrote"
if [ -z "$BUCKET" ] || [ ${#CREATED[@]} -eq 0 ]; then
  note "nothing to clean up"
else
  for p in "${CREATED[@]}"; do
    if [ "$CLEANUP" = 1 ]; then
      aws s3 rm "s3://$BUCKET/$p" --recursive --region "$REGION" >/dev/null 2>&1 \
        && ok "removed s3://$BUCKET/$p" || bad "could not remove s3://$BUCKET/$p"
    else
      note "aws s3 rm s3://$BUCKET/$p --recursive --region $REGION"
    fi
  done
fi
[ "$WITH_LABEL" = 1 ] && note "kept on purpose: app-uploads/labeled/ear/smoketest-label-0001/label.json (re-runs reuse it)"
echo

if [ "$FAIL" -eq 0 ]; then
  printf '\033[32mALL %d CHECKS PASSED\033[0m — routes match their contracts.\n\n' "$PASS"
else
  printf '\033[31m%d passed, %d FAILED\033[0m\n\n' "$PASS" "$FAIL"
fi
exit $([ "$FAIL" -eq 0 ] && echo 0 || echo 1)
