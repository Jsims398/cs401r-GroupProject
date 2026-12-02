# ── modules/model_release ────────────────────────────────────────────────────
# SageMaker registers a package as PendingManualApproval → EventBridge → dispatch
# Lambda → GitHub repository_dispatch "model-shadow" on the app repo.
# GitHub Actions in that repo assume GitHubModelRelease via OIDC to download the
# model and update its approval / stage metadata.
#
# The GitHub token secret is created EMPTY. Set its value by hand (see
# docs/model-release-runbook.md); it is never stored in Terraform.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  prefix        = "${var.project}-${var.environment}"
  function_name = "${local.prefix}-model-release-dispatch"
  # Only the default branch (repository_dispatch, push) and pull_request events may assume the role.
  github_oidc_subjects = coalesce(var.github_oidc_subjects, [
    "repo:${var.github_repo}:ref:refs/heads/main",
    "repo:${var.github_repo}:pull_request",
  ])
  package_arns = [
    for g in var.model_group_names :
    "arn:aws:sagemaker:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:model-package/${g}/*"
  ]
}

# ── GitHub token (value set outside Terraform) ───────────────────────────────

resource "aws_secretsmanager_secret" "github_token" {
  name                    = "${local.prefix}-github-dispatch-token"
  description             = "Fine-grained GitHub token for repository_dispatch on ${var.github_repo}"
  recovery_window_in_days = 0
}

# ── Dispatch Lambda ──────────────────────────────────────────────────────────

data "archive_file" "services" {
  type        = "zip"
  source_dir  = var.services_source_dir
  output_path = "${path.module}/.build/${local.prefix}-model-release.zip"
  excludes    = ["**/__pycache__/**", "requirements-dev.txt"]
}

resource "aws_cloudwatch_log_group" "dispatch" {
  name              = "/aws/lambda/${local.function_name}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "dispatch" {
  name = "${local.prefix}-ModelReleaseDispatch"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "dispatch" {
  name = "dispatch"
  role = aws_iam_role.dispatch.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.dispatch.arn}:*"
      },
      {
        Sid      = "ReadGitHubToken"
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = aws_secretsmanager_secret.github_token.arn
      }
    ]
  })
}

resource "aws_lambda_function" "dispatch" {
  function_name    = local.function_name
  description      = "SageMaker model package PendingManualApproval to GitHub model-shadow dispatch"
  role             = aws_iam_role.dispatch.arn
  runtime          = "python3.12"
  handler          = "model_release.dispatch.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 30
  memory_size      = 128

  environment {
    variables = {
      GITHUB_REPO             = var.github_repo
      GITHUB_TOKEN_SECRET_ARN = aws_secretsmanager_secret.github_token.arn
      GITHUB_API_URL          = var.github_api_url
      MODEL_GROUPS            = join(",", var.model_group_names)
    }
  }

  depends_on = [aws_cloudwatch_log_group.dispatch, aws_iam_role_policy.dispatch]
}

# ── EventBridge: pending model packages in our groups ───────────────────────

resource "aws_cloudwatch_event_rule" "pending_model" {
  name        = "${local.prefix}-model-pending-approval"
  description = "DxAI model package registered as PendingManualApproval"
  event_pattern = jsonencode({
    source        = ["aws.sagemaker"]
    "detail-type" = ["SageMaker Model Package State Change"]
    detail = {
      ModelPackageGroupName = var.model_group_names
      ModelApprovalStatus   = ["PendingManualApproval"]
      ModelPackageStatus    = ["Completed"]
    }
  })
}

resource "aws_cloudwatch_event_target" "dispatch" {
  rule = aws_cloudwatch_event_rule.pending_model.name
  arn  = aws_lambda_function.dispatch.arn
}

resource "aws_lambda_permission" "events" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.dispatch.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.pending_model.arn
}

# ── GitHub Actions OIDC role (used by the app repo workflows, P5) ───────────

resource "aws_iam_openid_connect_provider" "github" {
  count           = var.enable_github_oidc ? 1 : 0
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1", "1c58a3a8518e8759bf075b76b750d4f2df264fcd"]
}

resource "aws_iam_role" "github" {
  count = var.enable_github_oidc ? 1 : 0
  name  = "${local.prefix}-GitHubModelRelease"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github[0].arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = { "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com" }
        StringLike   = { "token.actions.githubusercontent.com:sub" = local.github_oidc_subjects }
      }
    }]
  })
}

resource "aws_iam_role_policy" "github" {
  count = var.enable_github_oidc ? 1 : 0
  name  = "model-release"
  role  = aws_iam_role.github[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadModels"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${var.artifacts_bucket_arn}/models/*"
      },
      {
        Sid       = "ListModels"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = var.artifacts_bucket_arn
        Condition = { StringLike = { "s3:prefix" = ["models/*"] } }
      },
      {
        Sid      = "DecryptModels"
        Effect   = "Allow"
        Action   = "kms:Decrypt"
        Resource = var.kms_key_arn
      },
      {
        Sid      = "ApproveModelPackages"
        Effect   = "Allow"
        Action   = ["sagemaker:DescribeModelPackage", "sagemaker:UpdateModelPackage"]
        Resource = local.package_arns
      }
    ]
  })
}
