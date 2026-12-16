# ── modules/retrain ──────────────────────────────────────────────────────────
# Automatic retraining around the SageMaker pipeline (docs/architecture.md §15):
#
#   hourly schedule → retrain-trigger Lambda: ≥ N new clinician labels for a modality
#                     → snapshot datasets/<m>/app_feedback/<ts>/ → start pipeline <prefix>-<m>
#   pipeline registers a winner as PendingManualApproval → (model_release module) shadow PR,
#                     trial, promote PR → a person merges → package Approved
#   Approved → model-publish Lambda → models/<m>/<version>/ bundle, then (publish_mode)
#                     shadow: model-admin publish_shadow starts a shadow trial (phones keep current)
#                     pointer: current.json (what phones download) | stage: bundle only | off
#   pipeline Failed/Stopped, publish blocked/failed → SNS alerts topic → email
#
# Both Lambdas share the services/ zip, like model_release and ingest_api.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  prefix      = "${var.project}-${var.environment}"
  account     = data.aws_caller_identity.current.account_id
  region      = data.aws_region.current.name
  data_arn    = "arn:aws:s3:::${var.data_bucket_name}"
  art_arn     = "arn:aws:s3:::${var.artifacts_bucket_name}"
  groups      = [for m in var.modalities : "${local.prefix}-${m}"]
  pipelines   = [for m in var.modalities : "arn:aws:sagemaker:${local.region}:${local.account}:pipeline/${local.prefix}-${m}"]
  packages    = [for g in local.groups : "arn:aws:sagemaker:${local.region}:${local.account}:model-package/${g}/*"]
  trigger_fn  = "${local.prefix}-retrain-trigger"
  publish_fn  = "${local.prefix}-model-publish"
  admin_fn    = "arn:aws:lambda:${local.region}:${local.account}:function:${var.model_admin_function_name}"
  lambda_root = { Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }
}

data "archive_file" "services" {
  type        = "zip"
  source_dir  = var.services_source_dir
  output_path = "${path.module}/.build/${local.prefix}-retrain.zip"
  excludes    = ["**/__pycache__/**", "requirements-dev.txt"]
}

# ── Alerts ───────────────────────────────────────────────────────────────────

resource "aws_sns_topic" "alerts" {
  name = "${local.prefix}-ml-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  for_each  = toset(var.alert_emails)
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = each.value
}

resource "aws_sns_topic_policy" "alerts" {
  arn = aws_sns_topic.alerts.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "EventBridgePipelineFailures"
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sns:Publish"
      Resource  = aws_sns_topic.alerts.arn
      Condition = { ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.pipeline_failed.arn } }
    }]
  })
}

resource "aws_cloudwatch_event_rule" "pipeline_failed" {
  name        = "${local.prefix}-pipeline-failed"
  description = "A DxAI training pipeline failed or was stopped"
  event_pattern = jsonencode({
    source        = ["aws.sagemaker"]
    "detail-type" = ["SageMaker Model Building Pipeline Execution Status Change"]
    detail = {
      currentPipelineExecutionStatus = ["Failed", "Stopped"]
      pipelineArn                    = local.pipelines
    }
  })
}

resource "aws_cloudwatch_event_target" "pipeline_failed" {
  rule = aws_cloudwatch_event_rule.pipeline_failed.name
  arn  = aws_sns_topic.alerts.arn
  input_transformer {
    input_paths = {
      pipeline  = "$.detail.pipelineArn"
      execution = "$.detail.pipelineExecutionArn"
      status    = "$.detail.currentPipelineExecutionStatus"
    }
    input_template = "\"DxAI pipeline <status>: <execution> (<pipeline>). See the failed step's reason in SageMaker. (A gate rejection does not end here: the execution succeeds without registering.)\""
  }
}

# ── Trigger Lambda (hourly) ──────────────────────────────────────────────────

resource "aws_cloudwatch_log_group" "trigger" {
  name              = "/aws/lambda/${local.trigger_fn}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "trigger" {
  name               = "${local.prefix}-RetrainTrigger"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [local.lambda_root] })
}

resource "aws_iam_role_policy" "trigger" {
  name = "retrain-trigger"
  role = aws_iam_role.trigger.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.trigger.arn}:*"
      },
      {
        Sid       = "ListLabelsExamsSnapshots"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = local.data_arn
        Condition = { StringLike = { "s3:prefix" = ["app-uploads/labeled/*", "app-uploads/raw/*", "datasets/*/app_feedback/*"] } }
      },
      {
        Sid      = "ReadLabelsExamsSnapshots"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = ["${local.data_arn}/app-uploads/labeled/*", "${local.data_arn}/app-uploads/raw/*", "${local.data_arn}/datasets/*/app_feedback/*"]
      },
      {
        Sid      = "WriteSnapshots"
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = "${local.data_arn}/datasets/*/app_feedback/*"
      },
      {
        Sid      = "UseDataKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      },
      {
        Sid      = "Pipelines"
        Effect   = "Allow"
        Action   = ["sagemaker:DescribePipeline", "sagemaker:ListPipelineExecutions", "sagemaker:StartPipelineExecution"]
        Resource = local.pipelines
      },
      {
        Sid      = "PendingCandidates"
        Effect   = "Allow"
        Action   = "sagemaker:ListModelPackages"
        Resource = "*"
      },
      {
        Sid      = "Alerts"
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = aws_sns_topic.alerts.arn
      }
    ]
  })
}

resource "aws_lambda_function" "trigger" {
  function_name    = local.trigger_fn
  description      = "Starts retraining when a modality has ${var.retrain_threshold} new clinician labels"
  role             = aws_iam_role.trigger.arn
  runtime          = "python3.12"
  handler          = "retrain.trigger.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 300
  memory_size      = 512

  environment {
    variables = {
      DATA_BUCKET       = var.data_bucket_name
      NAME_PREFIX       = local.prefix
      MODALITIES        = join(",", var.modalities)
      RETRAIN_THRESHOLD = tostring(var.retrain_threshold)
      COUNT_SOURCES     = join(",", var.count_sources)
      START_PIPELINES   = tostring(var.start_pipelines)
      ALERT_TOPIC_ARN   = aws_sns_topic.alerts.arn
    }
  }

  depends_on = [aws_cloudwatch_log_group.trigger, aws_iam_role_policy.trigger]
}

resource "aws_cloudwatch_event_rule" "check" {
  name                = "${local.prefix}-retrain-check"
  description         = "Count new clinician labels and start retraining when a modality has enough"
  schedule_expression = var.check_schedule
}

resource "aws_cloudwatch_event_target" "check" {
  rule = aws_cloudwatch_event_rule.check.name
  arn  = aws_lambda_function.trigger.arn
}

resource "aws_lambda_permission" "check" {
  statement_id  = "AllowScheduledCheck"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.trigger.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.check.arn
}

# ── Publish Lambda (on approval) ─────────────────────────────────────────────

resource "aws_cloudwatch_log_group" "publish" {
  name              = "/aws/lambda/${local.publish_fn}"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "publish" {
  name               = "${local.prefix}-ModelPublish"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [local.lambda_root] })
}

resource "aws_iam_role_policy" "publish" {
  name = "model-publish"
  role = aws_iam_role.publish.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Logs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.publish.arn}:*"
      },
      {
        Sid       = "ListModels"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = local.art_arn
        Condition = { StringLike = { "s3:prefix" = ["models/*"] } }
      },
      {
        Sid      = "ReadModels"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${local.art_arn}/models/*"
      },
      {
        Sid      = "WriteBundlesPointersLocks"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = [for m in var.modalities : "${local.art_arn}/models/${m}/*"]
      },
      {
        Sid      = "NeverTouchBaseline"
        Effect   = "Deny"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = "${local.art_arn}/models/baseline/*"
      },
      {
        Sid      = "UseArtifactsKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      },
      {
        Sid      = "Registry"
        Effect   = "Allow"
        Action   = ["sagemaker:DescribeModelPackage", "sagemaker:UpdateModelPackage"]
        Resource = local.packages
      },
      {
        Sid      = "Alerts"
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = aws_sns_topic.alerts.arn
      },
      {
        Sid      = "StartShadowTrial"
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = local.admin_fn
      }
    ]
  })
}

resource "aws_lambda_function" "publish" {
  function_name    = local.publish_fn
  description      = "Publishes an Approved pipeline model to models/<modality>/current.json"
  role             = aws_iam_role.publish.arn
  runtime          = "python3.12"
  handler          = "retrain.publish.handler"
  filename         = data.archive_file.services.output_path
  source_code_hash = data.archive_file.services.output_base64sha256
  timeout          = 120
  memory_size      = 512

  environment {
    variables = {
      ARTIFACTS_BUCKET     = var.artifacts_bucket_name
      MODEL_GROUPS         = join(",", local.groups)
      PUBLISH_MODE         = var.publish_mode
      MODEL_ADMIN_FUNCTION = var.model_admin_function_name
      ALERT_TOPIC_ARN      = aws_sns_topic.alerts.arn
    }
  }

  depends_on = [aws_cloudwatch_log_group.publish, aws_iam_role_policy.publish]
}

resource "aws_cloudwatch_event_rule" "approved" {
  name        = "${local.prefix}-model-approved"
  description = "A DxAI model package is Approved: publish it to phones"
  event_pattern = jsonencode({
    source        = ["aws.sagemaker"]
    "detail-type" = ["SageMaker Model Package State Change"]
    detail = {
      ModelApprovalStatus   = ["Approved"]
      ModelPackageGroupName = local.groups
      ModelPackageStatus    = ["Completed"]
    }
  })
}

resource "aws_cloudwatch_event_target" "approved" {
  rule = aws_cloudwatch_event_rule.approved.name
  arn  = aws_lambda_function.publish.arn
}

resource "aws_lambda_permission" "approved" {
  statement_id  = "AllowApprovedEvents"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.publish.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.approved.arn
}
