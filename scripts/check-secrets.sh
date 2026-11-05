#!/usr/bin/env bash
# check-secrets.sh
# Scans EVERY revision of this repository for committed credentials.
# Exit 0 = clean, exit 1 = findings, exit 2 = not a git repo.
#
# Looks for, across all commits on all branches and tags:
#   - AWS access key IDs: AKIA followed by 16 uppercase letters/digits
#   - AWS secret access keys assigned in config: aws_secret_access_key = <40 chars>
#   - GitHub tokens: ghp_/gho_/ghs_/ghu_ + 36 chars, or github_pat_ fine-grained tokens
#     (Phase 4.6 uses a GitHub token — it belongs in AWS Secrets Manager only)
#   - tracked terraform.tfvars, *.tfstate, .env, or generated backend.tf files
#
# Deliberately ignores:
#   - AKIAIOSFODNN7EXAMPLE, the AWS documentation placeholder that LocalStack
#     returns from `sts get-caller-identity`.
#   - The bare word "AKIA" in prose.
#
# Usage: bash scripts/check-secrets.sh   (from the repo root)

set -uo pipefail

if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "Not a git repository."; exit 2
fi

revs=$(git rev-list --all)
if [ -z "$revs" ]; then
  echo "No commits yet — nothing to scan."
  exit 0
fi

findings=0

report() {
  # $1 = heading, $2 = hits
  echo "== $1 =="
  if [ -n "$2" ]; then echo "$2"; findings=1; else echo "  none"; fi
}

hits=$(git grep -I -E -n -o 'AKIA[0-9A-Z]{16}' $revs 2>/dev/null \
  | grep -v 'AKIAIOSFODNN7EXAMPLE' || true)
report "AWS access key IDs (all revisions)" "$hits"

hits=$(git grep -I -E -n -i \
  'aws_secret_access_key[[:space:]]*[=:][[:space:]]*["'"'"']?[A-Za-z0-9/+]{40}' $revs 2>/dev/null || true)
report "AWS secret access keys in config (all revisions)" "$hits"

hits=$(git grep -I -E -n -o '(gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})' $revs 2>/dev/null || true)
report "GitHub tokens (all revisions)" "$hits"

hits=$(git log --all --name-only --pretty=format: 2>/dev/null \
  | grep -E '(^|/)(terraform\.tfvars|\.env|backend\.tf)$|\.tfstate(\.backup)?$' | sort -u || true)
report "Credential-bearing files ever tracked" "$hits"

echo
if [ "$findings" -eq 0 ]; then
  echo "CLEAN: no credentials found in git history."
else
  echo "FINDINGS ABOVE. Revoke/rotate the credential first, then remove it from history."
  exit 1
fi
