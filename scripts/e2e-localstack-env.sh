#!/usr/bin/env bash
# Sourced by the LocalStack e2e scripts. Pins every AWS call to LocalStack with test
# credentials, picks a working python, and puts python3 / aws shims on PATH (Git Bash's
# python3 is broken on Windows; awslocal segfaults). Never touches real AWS.
# Needs ENV_DIR (set by the caller) and a repo-root working directory.

unset AWS_PROFILE AWS_SESSION_TOKEN
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
export AWS_ENDPOINT_URL=http://localhost:4566

PY=.venv/bin/python; [ -x .venv/Scripts/python.exe ] && PY=.venv/Scripts/python.exe
[ -x "$PY" ] || PY=python
PY=$(cd "$(dirname "$PY")" && pwd)/$(basename "$PY")

tf_out() { terraform -chdir="$ENV_DIR" output -raw "$1"; }

ALERT_TOPIC_ARN=$(tf_out alert_topic_arn)
export AWS_REGION=${ALERT_TOPIC_ARN#arn:aws:sns:}; AWS_REGION=${AWS_REGION%%:*}
export AWS_DEFAULT_REGION=$AWS_REGION

SHIM_DIR=$(mktemp -d)
printf '#!/usr/bin/env bash\nexec "%s" "$@"\n' "$PY" > "$SHIM_DIR/python3"
AWS_EXE="/c/Program Files/Amazon/AWSCLIV2/aws.exe"
if [ -x "$AWS_EXE" ]; then
  printf '#!/usr/bin/env bash\nexec "%s" "$@"\n' "$AWS_EXE" > "$SHIM_DIR/aws"
fi
chmod +x "$SHIM_DIR"/*
export PATH="$SHIM_DIR:$PATH"
trap 'rm -rf "$SHIM_DIR"' EXIT
