"""Static checks on Terraform environments: validate (no AWS calls) and required outputs."""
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


def terraform(env: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["terraform", f"-chdir={ENVS / env}", *args, "-no-color"],
        capture_output=True, text=True, timeout=600,
    )


@pytest.mark.parametrize("env", ["local", "dev"])
def test_environment_validates(env):
    init = terraform(env, "init", "-backend=false", "-input=false")
    assert init.returncode == 0, init.stderr
    result = terraform(env, "validate")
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
