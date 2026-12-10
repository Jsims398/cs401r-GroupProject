"""Static checks on Terraform environments: validate (no AWS calls) and required outputs."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENVS = ROOT / "infrastructure" / "environments"

pytestmark = pytest.mark.skipif(shutil.which("terraform") is None, reason="terraform not installed")


def declared_outputs(env: str) -> set[str]:
    text = (ENVS / env / "outputs.tf").read_text(encoding="utf-8")
    return set(re.findall(r'^output\s+"([^"]+)"', text, re.M))


def terraform(env: str, *args: str, data_dir: Path | None = None) -> subprocess.CompletedProcess:
    """Run terraform in an environment, optionally with an isolated TF_DATA_DIR.

    Isolation matters once environments/dev has a real backend.tf: without it, init
    re-uses the live .terraform directory, tries to reach the S3 backend and fails
    without credentials. These checks must stay runnable with no AWS access.
    """
    env_vars = os.environ.copy()
    if data_dir is not None:
        env_vars["TF_DATA_DIR"] = str(data_dir)
    return subprocess.run(
        ["terraform", f"-chdir={ENVS / env}", *args, "-no-color"],
        capture_output=True, text=True, timeout=600, env=env_vars,
    )


@pytest.mark.parametrize("env", ["local", "dev"])
def test_environment_validates(env, tmp_path):
    data_dir = tmp_path / f"tfdata-{env}"
    init = terraform(env, "init", "-backend=false", "-input=false", data_dir=data_dir)
    assert init.returncode == 0, init.stderr
    result = terraform(env, "validate", data_dir=data_dir)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("env", ["local", "dev"])
def test_model_release_outputs_declared(env):
    assert {"dispatch_function_name", "dispatch_token_secret_arn", "event_rule_name", "github_role_arn"} <= declared_outputs(env)


@pytest.mark.parametrize("env", ["local", "dev"])
def test_ingest_api_outputs_declared(env):
    assert {"api_invoke_url", "rest_api_id", "api_key_value", "trials_table_name",
            "outcomes_table_name", "trial_admin_function_name"} <= declared_outputs(env)


def test_pending_rule_matches_only_completed_packages():
    text = (ROOT / "infrastructure/modules/model_release/main.tf").read_text(encoding="utf-8")
    assert 'ModelPackageStatus    = ["Completed"]' in text


def test_github_oidc_trust_limited_to_main_and_pull_requests():
    text = (ROOT / "infrastructure/modules/model_release/main.tf").read_text(encoding="utf-8")
    assert 'repo:${var.github_repo}:*"' not in text
    assert "github_oidc_subjects" in text


def test_ingest_role_can_list_raw_uploads_so_missing_keys_are_404():
    text = (ROOT / "infrastructure/modules/ingest_api/main.tf").read_text(encoding="utf-8")
    assert '"s3:ListBucket"' in text and '"app-uploads/raw/*"' in text


def test_model_dist_role_can_list_models_so_missing_pointers_are_404():
    text = (ROOT / "infrastructure/modules/ingest_api/main.tf").read_text(encoding="utf-8")
    # A missing current.json must reach the Lambda as NoSuchKey/404, not as an S3 403.
    assert "ListModelPrefixSoMissingPointersAre404" in text
    assert '"s3:prefix" = ["models/*"]' in text


def test_model_dist_route_is_wired_to_its_own_lambda():
    text = (ROOT / "infrastructure/modules/ingest_api/main.tf").read_text(encoding="utf-8")
    assert "models_latest = aws_lambda_function.model_dist.invoke_arn" in text
    assert "models_latest = aws_api_gateway_resource.model_latest.id" in text


@pytest.mark.parametrize("env", ["local", "dev"])
def test_shadow_release_outputs_declared(env):
    assert {"alert_topic_arn", "model_admin_function_name", "trial_digest_function_name"} <= declared_outputs(env)


def test_ingest_api_module_has_no_github_dependency():
    for name in ("main.tf", "variables.tf"):
        text = (ROOT / "infrastructure/modules/ingest_api" / name).read_text(encoding="utf-8")
        assert "GITHUB_" not in text and "github_" not in text, name


def test_model_admin_role_can_list_models_so_missing_keys_are_404():
    text = (ROOT / "infrastructure/modules/ingest_api/main.tf").read_text(encoding="utf-8")
    assert "ListModelPrefixForModelAdmin" in text
    assert '"model_admin.handler.handler"' in text


def _model_admin_policy() -> str:
    text = (ROOT / "infrastructure/modules/ingest_api/main.tf").read_text(encoding="utf-8")
    m = re.search(r'resource "aws_iam_role_policy" "model_admin" \{.*?\n\}\n', text, re.S)
    assert m
    return m.group(0)


def test_model_admin_can_write_only_pointer_files_in_s3():
    policy = _model_admin_policy()
    block = re.search(r'Sid\s*=\s*"ManageModelPointers".*?\n      \},', policy, re.S).group(0)
    assert "models/*/current.json" in block and "models/*/shadow.json" in block
    assert '/models/*"' not in block  # no wildcard write over published bundles
    assert "s3:GetObject" not in block


def test_model_admin_can_put_tombstone_rows():
    block = re.search(r'Sid\s*=\s*"Trials".*?Resource', _model_admin_policy(), re.S).group(0)
    assert "dynamodb:PutItem" in block and "dynamodb:UpdateItem" in block and "dynamodb:GetItem" in block


def test_dev_retrain_variable_gives_correct_apply_order():
    text = (ROOT / "infrastructure/environments/dev-retrain/variables.tf").read_text(encoding="utf-8")
    assert "apply dev first" not in text


def test_only_model_admin_policy_chain_excludes_lambda_invoke_for_ingest_and_digest():
    # Lambdas only notify; promotion is always human, so the internet-facing ingest role
    # and the digest role must not be able to invoke model_admin.
    text = (ROOT / "infrastructure/modules/ingest_api/main.tf").read_text(encoding="utf-8")
    for name in ("ingest", "digest"):
        m = re.search(rf'resource "aws_iam_role_policy" "{name}" \{{.*?\n\}}\n', text, re.S)
        assert m, name
        assert "lambda:InvokeFunction" not in m.group(0), name
