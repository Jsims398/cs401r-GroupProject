# ── observability ─────────────────────────────────────────────────────────────
# Ships CloudWatch logs to Grafana Loki:
#   log groups ──subscription filter──▶ log-forwarder Lambda ──HTTPS──▶ Loki push API
# Also creates the log groups that do not exist by default: API Gateway access logs and a
# log group that records SageMaker / Glue state-change events from EventBridge.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  prefix       = "${var.project}-${var.environment}"
  forwarder_fn = "${local.prefix}-log-forwarder"
  shipped = toset(concat(
    var.log_group_names,
    var.sagemaker_log_groups,
    [aws_cloudwatch_log_group.api_access.name, aws_cloudwatch_log_group.ml_events.name],
  ))
}

# ── Log groups created here ─────────────────────────────────────────────────────

resource "aws_cloudwatch_log_group" "api_access" {
  name              = "/aws/apigateway/${local.prefix}-access"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "ml_events" {
  name              = "/aws/events/${local.prefix}-ml-events"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "sagemaker" {
  for_each          = var.manage_sagemaker_log_groups ? toset(var.sagemaker_log_groups) : toset([])
  name              = each.value
  retention_in_days = var.log_retention_days
}

# ── API Gateway account role (required before any stage can write logs) ───────

resource "aws_iam_role" "apigw_logs" {
  count = var.manage_apigw_account_role ? 1 : 0
  name  = "${local.prefix}-apigw-cloudwatch"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "apigateway.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "apigw_logs" {
  count      = var.manage_apigw_account_role ? 1 : 0
  role       = aws_iam_role.apigw_logs[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
}

resource "aws_api_gateway_account" "this" {
  count               = var.manage_apigw_account_role ? 1 : 0
  cloudwatch_role_arn = aws_iam_role.apigw_logs[0].arn
  depends_on          = [aws_iam_role_policy_attachment.apigw_logs]
}

# ── SageMaker + Glue state changes → log group ─────────────────────────────────

resource "aws_cloudwatch_event_rule" "ml_events" {
  name        = "${local.prefix}-ml-events-to-logs"
  description = "SageMaker pipeline/job/model-package and Glue job state changes, kept as logs for Loki"
  event_pattern = jsonencode({
    source = ["aws.sagemaker", "aws.glue"]
    detail-type = [
      "SageMaker Model Building Pipeline Execution Status Change",
      "SageMaker Model Building Pipeline Execution Step Status Change",
      "SageMaker Training Job State Change",
      "SageMaker Processing Job State Change",
      "SageMaker Model Package State Change",
      "Glue Job State Change",
    ]
  })
}

resource "aws_cloudwatch_event_target" "ml_events" {
  rule = aws_cloudwatch_event_rule.ml_events.name
  arn  = aws_cloudwatch_log_group.ml_events.arn
}

resource "aws_cloudwatch_log_resource_policy" "ml_events" {
  policy_name = "${local.prefix}-ml-events"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = ["events.amazonaws.com", "delivery.logs.amazonaws.com"] }
      Action    = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource  = "${aws_cloudwatch_log_group.ml_events.arn}:*"
    }]
  })
}

# ── Forwarder Lambda ───────────────────────────────────────────────────────────

data "archive_file" "services" {
  type        = "zip"
  source_dir  = var.services_source_dir
  output_path = "${path.module}/.build/${local.prefix}-log-forwarder.zip"
  excludes    = ["**/__pycache__/**", "requirements-dev.txt"]
}

resource "aws_secretsmanager_secret" "loki_auth" {
  name        = "${local.prefix}/loki-auth"
  description = "Loki credentials JSON: {\"username\",\"password\"} or {\"token\"}, optional \"tenant\". Value set by a person, never in tfvars."
}

resource "aws_cloudwatch_log_group" "forwarder" {
  # Not shipped to Loki itself (would loop).
  name              = "/aws/lambda/${local.forwarder_fn}"
  retention_in_days = 14
}

resource "aws_iam_role" "forwarder" {
  name = "${local.prefix}-log-forwarder"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "forwarder" {
  name = "log-forwarder"
  role = aws_iam_role.forwarder.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.forwarder.arn}:*"
      },
      {
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = aws_secretsmanager_secret.loki_auth.arn
      },
    ]
  })
}

resource "aws_lambda_function" "forwarder" {
  function_name    = local.forwarder_fn
  description      = "CloudWatch Logs subscription to Grafana Loki"
  role             = aws_iam_role.forwarder.arn
  runtime          = "python3.12"
  handler          = "log_forwarder.handler.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 30
  memory_size      = 128
  # Excess invocations are throttled; CloudWatch Logs retries delivery, so logs arrive late, not lost.
  reserved_concurrent_executions = var.forwarder_reserved_concurrency

  environment {
    variables = {
      LOKI_URL             = var.loki_url
      LOKI_AUTH_SECRET_ARN = var.loki_auth_enabled ? aws_secretsmanager_secret.loki_auth.arn : ""
      NAME_PREFIX          = local.prefix
      ENVIRONMENT          = var.environment
    }
  }

  depends_on = [aws_cloudwatch_log_group.forwarder, aws_iam_role_policy.forwarder]
}

resource "aws_lambda_permission" "logs" {
  statement_id   = "AllowCloudWatchLogs"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.forwarder.function_name
  principal      = "logs.amazonaws.com"
  source_account = data.aws_caller_identity.current.account_id
  source_arn     = "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:*"
}

resource "aws_cloudwatch_log_subscription_filter" "to_loki" {
  for_each        = local.shipped
  name            = "${local.prefix}-to-loki"
  log_group_name  = each.value
  filter_pattern  = ""
  destination_arn = aws_lambda_function.forwarder.arn

  depends_on = [aws_lambda_permission.logs, aws_cloudwatch_log_group.sagemaker]
}
