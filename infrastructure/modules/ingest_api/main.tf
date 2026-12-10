# ── modules/ingest_api ───────────────────────────────────────────────────────
# REST API (API key + usage plan) for the app:
#   POST /uploads                      presigned S3 POSTs for an exam (app ingest contract)
#   POST /uploads/{examId}/complete    marks an exam upload complete
#   POST /exams/{examId}/label         clinician label; counts toward the shadow trial
# plus the trial-admin Lambda the app repo workflows invoke (P5).

locals {
  prefix   = "${var.project}-${var.environment}"
  ingest   = "${local.prefix}-ingest"
  admin    = "${local.prefix}-trial-admin"
  dist     = "${local.prefix}-model-dist"
  outcomes = "${local.prefix}-label-outcomes"
  trials   = "${local.prefix}-shadow-trials"
  models   = "${local.prefix}-model-admin"
  digest   = "${local.prefix}-trial-digest"
}

# ── DynamoDB ─────────────────────────────────────────────────────────────────

resource "aws_dynamodb_table" "outcomes" {
  name         = local.outcomes
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "examId"

  attribute {
    name = "examId"
    type = "S"
  }

  attribute {
    name = "trial"
    type = "S"
  }

  global_secondary_index {
    name            = "trial-index"
    hash_key        = "trial"
    projection_type = "ALL"
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = var.kms_key_arn
  }

  point_in_time_recovery {
    enabled = var.enable_pitr
  }
}

resource "aws_dynamodb_table" "trials" {
  name         = local.trials
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "modality"
  range_key    = "pair"

  attribute {
    name = "modality"
    type = "S"
  }

  attribute {
    name = "pair"
    type = "S"
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = var.kms_key_arn
  }

  point_in_time_recovery {
    enabled = var.enable_pitr
  }
}

# ── Lambda code ──────────────────────────────────────────────────────────────

data "archive_file" "services" {
  type        = "zip"
  source_dir  = var.services_source_dir
  output_path = "${path.module}/.build/${local.prefix}-ingest.zip"
  excludes    = ["**/__pycache__/**", "requirements-dev.txt"]
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# ── Ingest Lambda ────────────────────────────────────────────────────────────

resource "aws_cloudwatch_log_group" "ingest" {
  name              = "/aws/lambda/${local.ingest}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "ingest" {
  name               = "${local.prefix}-IngestApi"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy" "ingest" {
  name = "ingest"
  role = aws_iam_role.ingest.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.ingest.arn}:*"
      },
      {
        Sid    = "WriteUploadsAndLabels"
        Effect = "Allow"
        Action = ["s3:PutObject"]
        Resource = [
          "${var.data_bucket_arn}/app-uploads/raw/*",
          "${var.data_bucket_arn}/app-uploads/labeled/*"
        ]
      },
      {
        # Without ListBucket, S3 answers HEAD on a missing key with 403, not 404, and
        # /complete probes four modality prefixes.
        Sid       = "ListRawUploads"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = var.data_bucket_arn
        Condition = { StringLike = { "s3:prefix" = ["app-uploads/raw/*"] } }
      },
      {
        Sid      = "CheckUploads"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${var.data_bucket_arn}/app-uploads/raw/*"
      },
      {
        Sid      = "EncryptUploads"
        Effect   = "Allow"
        Action   = ["kms:GenerateDataKey", "kms:Decrypt", "kms:Encrypt"]
        Resource = var.kms_key_arn
      },
      {
        Sid    = "TrialTables"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
          "dynamodb:Query", "dynamodb:ConditionCheckItem"
        ]
        Resource = [
          aws_dynamodb_table.outcomes.arn,
          "${aws_dynamodb_table.outcomes.arn}/index/*",
          aws_dynamodb_table.trials.arn
        ]
      },
      {
        Sid      = "PublishAlerts"
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = var.alert_topic_arn
      }
    ]
  })
}

resource "aws_lambda_function" "ingest" {
  function_name    = local.ingest
  description      = "App ingest + clinician label API"
  role             = aws_iam_role.ingest.arn
  runtime          = "python3.12"
  handler          = "ingest.handler.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 25 # under the 29 s API Gateway limit; stale decisions are re-sent anyway
  memory_size      = 256

  environment {
    variables = {
      DATA_BUCKET          = var.data_bucket_name
      OUTCOMES_TABLE       = aws_dynamodb_table.outcomes.name
      TRIALS_TABLE         = aws_dynamodb_table.trials.name
      N_MIN                = tostring(var.n_min)
      N_MAX                = tostring(var.n_max)
      P_MAX                = tostring(var.p_max)
      ALERT_TOPIC_ARN      = var.alert_topic_arn
      MODEL_ADMIN_FUNCTION = local.models
      S3_ENDPOINT_URL      = var.s3_endpoint_url
    }
  }

  depends_on = [aws_cloudwatch_log_group.ingest, aws_iam_role_policy.ingest]
}

# ── Trial admin Lambda (invoked by GitHub workflows, not by the API) ─────────

resource "aws_cloudwatch_log_group" "admin" {
  name              = "/aws/lambda/${local.admin}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "admin" {
  name               = "${local.prefix}-TrialAdmin"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy" "admin" {
  name = "trial-admin"
  role = aws_iam_role.admin.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.admin.arn}:*"
      },
      {
        Sid      = "Trials"
        Effect   = "Allow"
        Action   = ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:UpdateItem"]
        Resource = aws_dynamodb_table.trials.arn
      },
      {
        Sid      = "DecryptTables"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_lambda_function" "admin" {
  function_name    = local.admin
  description      = "Supersede / close shadow trials (called by app repo workflows)"
  role             = aws_iam_role.admin.arn
  runtime          = "python3.12"
  handler          = "shadow_trials.admin.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 15
  memory_size      = 128

  environment {
    variables = {
      TRIALS_TABLE = aws_dynamodb_table.trials.name
    }
  }

  depends_on = [aws_cloudwatch_log_group.admin, aws_iam_role_policy.admin]
}

# ── Model distribution Lambda (GET a model manifest for the app) ────────────

resource "aws_cloudwatch_log_group" "model_dist" {
  name              = "/aws/lambda/${local.dist}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "model_dist" {
  name               = "${local.prefix}-ModelDistribution"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy" "model_dist" {
  name = "model-distribution"
  role = aws_iam_role.model_dist.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.model_dist.arn}:*"
      },
      {
        # Read-only, and only the models/ prefix: this role can never touch uploaded exams.
        Sid      = "ReadModelBundles"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = "${var.artifacts_bucket_arn}/models/*"
      },
      {
        # Same trap as the ingest role: without ListBucket, S3 answers a missing
        # current.json with 403 instead of 404, so an unpublished modality would look
        # like a server fault rather than the "nothing published yet" case the app expects.
        Sid       = "ListModelPrefixSoMissingPointersAre404"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = var.artifacts_bucket_arn
        Condition = { StringLike = { "s3:prefix" = ["models/*"] } }
      },
      {
        # Presigning a GET delegates the signer's permission, including KMS decrypt.
        Sid      = "DecryptModelBundles"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_lambda_function" "model_dist" {
  function_name    = local.dist
  description      = "Model distribution: current bundle manifest + presigned GET"
  role             = aws_iam_role.model_dist.arn
  runtime          = "python3.12"
  handler          = "model_dist.handler.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 10
  memory_size      = 128

  environment {
    variables = {
      ARTIFACTS_BUCKET = var.artifacts_bucket_name
      PRESIGN_EXPIRY_S = tostring(var.presign_expiry_seconds)
      S3_ENDPOINT_URL  = var.s3_endpoint_url
    }
  }

  depends_on = [aws_cloudwatch_log_group.model_dist, aws_iam_role_policy.model_dist]
}

# ── Model admin Lambda (promote / retire / rollback; invoked, not routed) ────

resource "aws_cloudwatch_log_group" "model_admin" {
  name              = "/aws/lambda/${local.models}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "model_admin" {
  name               = "${local.prefix}-ModelAdmin"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy" "model_admin" {
  name = "model-admin"
  role = aws_iam_role.model_admin.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.model_admin.arn}:*"
      },
      {
        Sid      = "ReadModels"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${var.artifacts_bucket_arn}/models/*"
      },
      {
        # The Lambda only ever writes or deletes the two pointer files, never a published bundle.
        Sid    = "ManageModelPointers"
        Effect = "Allow"
        Action = ["s3:PutObject", "s3:DeleteObject"]
        Resource = [
          "${var.artifacts_bucket_arn}/models/*/current.json",
          "${var.artifacts_bucket_arn}/models/*/shadow.json",
        ]
      },
      {
        # Without ListBucket a missing key is a 403, not the 404 the handler expects.
        Sid       = "ListModelPrefixForModelAdmin"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = var.artifacts_bucket_arn
        Condition = { StringLike = { "s3:prefix" = ["models/*"] } }
      },
      {
        Sid      = "Trials"
        Effect   = "Allow"
        Action   = ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:PutItem"] # GetItem: refuse closed versions; PutItem: tombstone rows
        Resource = aws_dynamodb_table.trials.arn
      },
      {
        Sid      = "EncryptModelsAndTables"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_lambda_function" "model_admin" {
  function_name    = local.models
  description      = "Promote, retire and roll back shadow models (invoked by engineers and the retrain publish Lambda; never by the ingest or digest Lambdas)"
  role             = aws_iam_role.model_admin.arn
  runtime          = "python3.12"
  handler          = "model_admin.handler.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 30
  memory_size      = 256

  environment {
    variables = {
      ARTIFACTS_BUCKET = var.artifacts_bucket_name
      TRIALS_TABLE     = aws_dynamodb_table.trials.name
      S3_ENDPOINT_URL  = var.s3_endpoint_url
    }
  }

  depends_on = [aws_cloudwatch_log_group.model_admin, aws_iam_role_policy.model_admin]
}

# ── Trial digest Lambda (daily summary of open trials) ───────────────────────

resource "aws_cloudwatch_log_group" "digest" {
  name              = "/aws/lambda/${local.digest}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "digest" {
  name               = "${local.prefix}-TrialDigest"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy" "digest" {
  name = "trial-digest"
  role = aws_iam_role.digest.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.digest.arn}:*"
      },
      {
        Sid      = "ReadTrials"
        Effect   = "Allow"
        Action   = ["dynamodb:Query"]
        Resource = aws_dynamodb_table.trials.arn
      },
      {
        Sid      = "DecryptTables"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = var.kms_key_arn
      },
      {
        Sid      = "PublishAlerts"
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = var.alert_topic_arn
      }
    ]
  })
}

resource "aws_lambda_function" "digest" {
  function_name    = local.digest
  description      = "Daily digest of open shadow trials"
  role             = aws_iam_role.digest.arn
  runtime          = "python3.12"
  handler          = "shadow_trials.digest.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 30
  memory_size      = 128

  environment {
    variables = {
      TRIALS_TABLE         = aws_dynamodb_table.trials.name
      ALERT_TOPIC_ARN      = var.alert_topic_arn
      MODEL_ADMIN_FUNCTION = local.models
      N_MIN                = tostring(var.n_min)
      N_MAX                = tostring(var.n_max)
      P_MAX                = tostring(var.p_max)
    }
  }

  depends_on = [aws_cloudwatch_log_group.digest, aws_iam_role_policy.digest]
}

resource "aws_cloudwatch_event_rule" "digest" {
  name                = local.digest
  description         = "Daily shadow trial digest"
  schedule_expression = var.digest_schedule
}

resource "aws_cloudwatch_event_target" "digest" {
  rule = aws_cloudwatch_event_rule.digest.name
  arn  = aws_lambda_function.digest.arn
}

resource "aws_lambda_permission" "digest" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.digest.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.digest.arn
}

# ── REST API ─────────────────────────────────────────────────────────────────

resource "aws_api_gateway_rest_api" "this" {
  name        = "${local.prefix}-ingest-api"
  description = "DxAI app ingest and clinician label API"

  endpoint_configuration {
    types = ["REGIONAL"]
  }
}

resource "aws_api_gateway_resource" "uploads" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_rest_api.this.root_resource_id
  path_part   = "uploads"
}

resource "aws_api_gateway_resource" "upload_exam" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.uploads.id
  path_part   = "{examId}"
}

resource "aws_api_gateway_resource" "complete" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.upload_exam.id
  path_part   = "complete"
}

resource "aws_api_gateway_resource" "exams" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_rest_api.this.root_resource_id
  path_part   = "exams"
}

resource "aws_api_gateway_resource" "exam" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.exams.id
  path_part   = "{examId}"
}

resource "aws_api_gateway_resource" "label" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.exam.id
  path_part   = "label"
}

resource "aws_api_gateway_resource" "models" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_rest_api.this.root_resource_id
  path_part   = "models"
}

resource "aws_api_gateway_resource" "model_modality" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.models.id
  path_part   = "{modality}"
}

resource "aws_api_gateway_resource" "model_latest" {
  rest_api_id = aws_api_gateway_rest_api.this.id
  parent_id   = aws_api_gateway_resource.model_modality.id
  path_part   = "latest"
}

locals {
  # Route name => resource, and route name => the Lambda that serves it.
  routes = {
    uploads       = aws_api_gateway_resource.uploads.id
    complete      = aws_api_gateway_resource.complete.id
    label         = aws_api_gateway_resource.label.id
    models_latest = aws_api_gateway_resource.model_latest.id
  }
  route_targets = {
    uploads       = aws_lambda_function.ingest.invoke_arn
    complete      = aws_lambda_function.ingest.invoke_arn
    label         = aws_lambda_function.ingest.invoke_arn
    models_latest = aws_lambda_function.model_dist.invoke_arn
  }
}

resource "aws_api_gateway_method" "post" {
  for_each         = local.routes
  rest_api_id      = aws_api_gateway_rest_api.this.id
  resource_id      = each.value
  http_method      = "POST"
  authorization    = "NONE"
  api_key_required = true
}

resource "aws_api_gateway_integration" "post" {
  for_each                = local.routes
  rest_api_id             = aws_api_gateway_rest_api.this.id
  resource_id             = each.value
  http_method             = aws_api_gateway_method.post[each.key].http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST"
  uri                     = local.route_targets[each.key]
}

resource "aws_lambda_permission" "api" {
  statement_id  = "AllowApiGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.ingest.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.this.execution_arn}/*/POST/*"
}

resource "aws_lambda_permission" "api_model_dist" {
  statement_id  = "AllowApiGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.model_dist.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.this.execution_arn}/*/POST/*"
}

resource "aws_api_gateway_deployment" "this" {
  rest_api_id = aws_api_gateway_rest_api.this.id

  triggers = {
    redeploy = sha1(jsonencode([
      local.routes,
      [for k, m in aws_api_gateway_method.post : m.id],
      [for k, i in aws_api_gateway_integration.post : i.id],
    ]))
  }

  lifecycle {
    create_before_destroy = true
  }

  depends_on = [aws_api_gateway_integration.post]
}

resource "aws_api_gateway_stage" "v1" {
  rest_api_id   = aws_api_gateway_rest_api.this.id
  deployment_id = aws_api_gateway_deployment.this.id
  stage_name    = "v1"

  # Access logs (one JSON line per request) when an observability log group is passed in.
  # Latency fields feed the "performance under load" panels in Grafana.
  dynamic "access_log_settings" {
    for_each = var.access_log_group_arn == "" ? [] : [var.access_log_group_arn]
    content {
      destination_arn = access_log_settings.value
      format = jsonencode({
        requestId          = "$context.requestId"
        requestTime        = "$context.requestTimeEpoch"
        httpMethod         = "$context.httpMethod"
        resourcePath       = "$context.resourcePath"
        status             = "$context.status"
        responseLatency    = "$context.responseLatency"
        integrationLatency = "$context.integrationLatency"
        integrationStatus  = "$context.integrationStatus"
        responseLength     = "$context.responseLength"
        apiKeyId           = "$context.identity.apiKeyId"
        errorMessage       = "$context.error.message"
      })
    }
  }
}

# Per-method CloudWatch metrics + ERROR-level execution logs (needs the account log role,
# which the observability module sets; so only when access logs are on).
resource "aws_api_gateway_method_settings" "all" {
  count       = var.access_log_group_arn == "" ? 0 : 1
  rest_api_id = aws_api_gateway_rest_api.this.id
  stage_name  = aws_api_gateway_stage.v1.stage_name
  method_path = "*/*"

  settings {
    metrics_enabled = true
    logging_level   = "ERROR"
  }
}

resource "aws_api_gateway_api_key" "app" {
  name        = "${local.prefix}-app"
  description = "Key entered in the app Settings page"
}

resource "aws_api_gateway_usage_plan" "app" {
  name = "${local.prefix}-app"

  api_stages {
    api_id = aws_api_gateway_rest_api.this.id
    stage  = aws_api_gateway_stage.v1.stage_name
  }

  throttle_settings {
    rate_limit  = var.throttle_rate_limit
    burst_limit = var.throttle_burst_limit
  }
}

resource "aws_api_gateway_usage_plan_key" "app" {
  key_id        = aws_api_gateway_api_key.app.id
  key_type      = "API_KEY"
  usage_plan_id = aws_api_gateway_usage_plan.app.id
}
