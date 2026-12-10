# ── environments/local ───────────────────────────────────────────────────────
# Same modules as environments/dev, applied to LocalStack (make local-validate).
# Free, no AWS account needed. SageMaker is not in LocalStack Community, so the
# sagemaker and ml_pipeline modules are never called here; model_release runs
# against group names built from the naming convention.
#
# Differences from dev: no S3 endpoint, no lifecycle rules, buckets force-destroyable.

locals {
  data_prefixes = [
    "datasets/",
    "app-uploads/raw/",
    "app-uploads/labeled/",
    "app-uploads/quarantine/",
    "processed/",
  ]
  artifacts_prefixes = [
    "models/",
    "models/baseline/",
    "pipeline/",
    "code/",
  ]
}

module "vpc" {
  source             = "../../modules/vpc"
  project            = var.project
  environment        = var.environment
  availability_zone  = "${var.aws_region}a"
  enable_nat_gateway = false
  enable_s3_endpoint = false
}

module "kms" {
  source      = "../../modules/kms"
  project     = var.project
  environment = var.environment
}

module "data_bucket" {
  source                 = "../../modules/storage"
  project                = var.project
  environment            = var.environment
  bucket_suffix          = "data"
  kms_key_arn            = module.kms.key_arn
  prefixes               = local.data_prefixes
  force_destroy          = true
  enable_lifecycle_rules = false
}

module "artifacts_bucket" {
  source                 = "../../modules/storage"
  project                = var.project
  environment            = var.environment
  bucket_suffix          = "artifacts"
  kms_key_arn            = module.kms.key_arn
  prefixes               = local.artifacts_prefixes
  force_destroy          = true
  enable_lifecycle_rules = false
}

module "iam" {
  source               = "../../modules/iam"
  project              = var.project
  environment          = var.environment
  data_bucket_arn      = module.data_bucket.bucket_arn
  artifacts_bucket_arn = module.artifacts_bucket.bucket_arn
  kms_key_arn          = module.kms.key_arn
}

module "model_release" {
  source               = "../../modules/model_release"
  project              = var.project
  environment          = var.environment
  github_repo          = var.github_repo
  model_group_names    = [for m in ["heart", "lung", "ear", "skin"] : "${var.project}-${var.environment}-${m}"]
  artifacts_bucket_arn = module.artifacts_bucket.bucket_arn
  kms_key_arn          = module.kms.key_arn
  services_source_dir  = "${path.root}/../../../services"
  # Lambda containers reach the GitHub stub (tests/e2e/github_stub.py) on the host.
  github_api_url = "http://host.docker.internal:8765"
}

# No retrain module here (LocalStack has no SageMaker), so this env owns the topic that
# environments/dev-retrain creates in dev.
resource "aws_sns_topic" "alerts" {
  name = "${var.project}-${var.environment}-ml-alerts"
}

locals {
  alert_topic_arn = aws_sns_topic.alerts.arn
}

module "ingest_api" {
  source                = "../../modules/ingest_api"
  project               = var.project
  environment           = var.environment
  data_bucket_arn       = module.data_bucket.bucket_arn
  data_bucket_name      = module.data_bucket.bucket_name
  artifacts_bucket_arn  = module.artifacts_bucket.bucket_arn
  artifacts_bucket_name = module.artifacts_bucket.bucket_name
  kms_key_arn           = module.kms.key_arn
  services_source_dir   = "${path.root}/../../../services"
  alert_topic_arn       = local.alert_topic_arn
  # Small thresholds so the local end-to-end test decides after a few labels.
  n_min       = 6
  n_max       = 10
  p_max       = 0.05
  enable_pitr = false
  # Presigned POST URLs must work from the host and from Lambda containers.
  s3_endpoint_url = "https://s3.localhost.localstack.cloud:4566"
}

# GitHub Actions (model_release OIDC role) may invoke the trial admin Lambda (P5 workflows).
resource "aws_iam_role_policy" "github_trial_admin" {
  name = "trial-admin-invoke"
  role = module.model_release.github_role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = module.ingest_api.trial_admin_function_arn
    }]
  })
}
