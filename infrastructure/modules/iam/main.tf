# ── modules/iam ──────────────────────────────────────────────────────────────
# Two least-privilege roles, scoped to the real bucket / key ARNs:
#
#   MLEngineer    SageMaker execution role: training, processing, pipelines,
#                 model registry, Studio. Trusted by sagemaker.amazonaws.com.
#   DataUploader  For people running scripts/upload-*.sh: datasets, app exports,
#                 labels, baseline models. Trusted by IAM principals in this account.
#
# The GitHub model-release role is added in Phase 4.6 (modules/model_release).

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id      = data.aws_caller_identity.current.account_id
  region          = data.aws_region.current.name
  sagemaker_scope = "arn:aws:sagemaker:${local.region}:${local.account_id}:*"
  # Fails at plan time if the region is missing from var.dlc_ecr_account_ids.
  ecr_repo_arns = [for acct in var.dlc_ecr_account_ids[local.region] : "arn:aws:ecr:${local.region}:${acct}:repository/*"]
}

# ═════════════════════════════════════════════════════════════════════════════
# MLEngineer — SageMaker execution role
# ═════════════════════════════════════════════════════════════════════════════

resource "aws_iam_role" "ml_engineer" {
  name = "${var.project}-${var.environment}-MLEngineer"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Principal = { Service = "sagemaker.amazonaws.com" }
        Action    = "sts:AssumeRole"
      }
    ]
  })
  tags = { Name = "${var.project}-${var.environment}-MLEngineer" }
}

resource "aws_iam_policy" "ml_engineer" {
  name        = "${var.project}-${var.environment}-MLEngineerPolicy"
  description = "Least-privilege SageMaker execution policy for DxAI training pipelines"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SageMakerJobsPipelinesRegistry"
        Effect = "Allow"
        Action = [
          "sagemaker:CreateTrainingJob", "sagemaker:DescribeTrainingJob", "sagemaker:StopTrainingJob",
          "sagemaker:CreateProcessingJob", "sagemaker:DescribeProcessingJob", "sagemaker:StopProcessingJob",
          "sagemaker:CreatePipeline", "sagemaker:UpdatePipeline", "sagemaker:DescribePipeline",
          "sagemaker:StartPipelineExecution", "sagemaker:DescribePipelineExecution",
          "sagemaker:ListPipelineExecutionSteps", "sagemaker:DescribePipelineDefinitionForExecution",
          "sagemaker:CreateModelPackage", "sagemaker:DescribeModelPackage", "sagemaker:ListModelPackages",
          "sagemaker:DescribeModelPackageGroup",
          "sagemaker:AddTags", "sagemaker:ListTags"
        ]
        Resource = local.sagemaker_scope
      },
      {
        Sid    = "StudioSelfService"
        Effect = "Allow"
        Action = [
          "sagemaker:DescribeDomain", "sagemaker:ListDomains",
          "sagemaker:DescribeUserProfile", "sagemaker:ListUserProfiles",
          "sagemaker:DescribeSpace", "sagemaker:ListSpaces", "sagemaker:CreateSpace",
          "sagemaker:UpdateSpace", "sagemaker:DeleteSpace",
          "sagemaker:DescribeApp", "sagemaker:ListApps", "sagemaker:CreateApp", "sagemaker:DeleteApp",
          "sagemaker:CreatePresignedDomainUrl"
        ]
        Resource = local.sagemaker_scope
      },
      {
        Sid      = "PassSelfToSageMaker"
        Effect   = "Allow"
        Action   = "iam:PassRole"
        Resource = aws_iam_role.ml_engineer.arn
        Condition = {
          StringEquals = { "iam:PassedToService" = "sagemaker.amazonaws.com" }
        }
      },
      {
        Sid    = "ReadTrainingData"
        Effect = "Allow"
        Action = ["s3:GetObject"]
        Resource = [
          "${var.data_bucket_arn}/datasets/*",
          "${var.data_bucket_arn}/app-uploads/labeled/*",
          "${var.data_bucket_arn}/processed/*"
        ]
      },
      {
        Sid      = "WriteProcessedData"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = "${var.data_bucket_arn}/processed/*"
      },
      {
        Sid    = "ReadWriteArtifacts"
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = [
          "${var.artifacts_bucket_arn}/models/*",
          "${var.artifacts_bucket_arn}/pipeline/*",
          "${var.artifacts_bucket_arn}/code/*"
        ]
      },
      {
        Sid      = "ProtectBaselineModels"
        Effect   = "Deny"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = "${var.artifacts_bucket_arn}/models/baseline/*"
      },
      {
        Sid      = "ListBuckets"
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
        Resource = [var.data_bucket_arn, var.artifacts_bucket_arn]
      },
      {
        Sid      = "UseDataKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
        Resource = var.kms_key_arn
      },
      {
        Sid    = "SageMakerLogs"
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup", "logs:CreateLogStream",
          "logs:PutLogEvents", "logs:DescribeLogStreams"
        ]
        Resource = "arn:aws:logs:${local.region}:${local.account_id}:log-group:/aws/sagemaker/*"
      },
      {
        Sid      = "SageMakerMetrics"
        Effect   = "Allow"
        Action   = "cloudwatch:PutMetricData"
        Resource = "*"
        Condition = {
          StringLike = { "cloudwatch:namespace" = "/aws/sagemaker/*" }
        }
      },
      {
        # GetAuthorizationToken does not support resource-level permissions.
        Sid      = "EcrAuth"
        Effect   = "Allow"
        Action   = "ecr:GetAuthorizationToken"
        Resource = "*"
      },
      {
        Sid    = "PullAwsPrebuiltContainers"
        Effect = "Allow"
        Action = [
          "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"
        ]
        Resource = local.ecr_repo_arns
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "ml_engineer" {
  role       = aws_iam_role.ml_engineer.name
  policy_arn = aws_iam_policy.ml_engineer.arn
}

# ═════════════════════════════════════════════════════════════════════════════
# DataUploader — people uploading datasets / app exports / baselines
# ═════════════════════════════════════════════════════════════════════════════

resource "aws_iam_role" "data_uploader" {
  name = "${var.project}-${var.environment}-DataUploader"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Any IAM principal in this account that is itself allowed sts:AssumeRole
        # on this role (e.g. group members' IAM users).
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${local.account_id}:root" }
        Action    = "sts:AssumeRole"
      }
    ]
  })
  tags = { Name = "${var.project}-${var.environment}-DataUploader" }
}

resource "aws_iam_policy" "data_uploader" {
  name        = "${var.project}-${var.environment}-DataUploaderPolicy"
  description = "Upload datasets, app exports, labels and baseline models; nothing else"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "UploadData"
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject"]
        Resource = [
          "${var.data_bucket_arn}/datasets/*",
          "${var.data_bucket_arn}/app-uploads/raw/*",
          "${var.data_bucket_arn}/app-uploads/labeled/*",
          "${var.data_bucket_arn}/app-uploads/quarantine/*"
        ]
      },
      {
        Sid      = "SeedBaselineModels"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject"]
        Resource = "${var.artifacts_bucket_arn}/models/baseline/*"
      },
      {
        Sid      = "ListBuckets"
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
        Resource = [var.data_bucket_arn, var.artifacts_bucket_arn]
      },
      {
        Sid      = "UseDataKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "data_uploader" {
  role       = aws_iam_role.data_uploader.name
  policy_arn = aws_iam_policy.data_uploader.arn
}
