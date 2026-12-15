# ── environments/dev ─────────────────────────────────────────────────────────
# Real AWS. Remote state in S3 (see backend.tf.example + scripts/bootstrap-state.sh).
# Phase 4 adds the sagemaker and ml_pipeline modules; Phase 4.6 adds model_release.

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
  source              = "../../modules/vpc"
  project             = var.project
  environment         = var.environment
  vpc_cidr            = var.vpc_cidr
  public_subnet_cidr  = var.public_subnet_cidr
  private_subnet_cidr = var.private_subnet_cidr
  availability_zone   = var.availability_zone
  enable_nat_gateway  = var.enable_nat_gateway
  enable_s3_endpoint  = true
}

module "kms" {
  source      = "../../modules/kms"
  project     = var.project
  environment = var.environment
}

module "data_bucket" {
  source                             = "../../modules/storage"
  project                            = var.project
  environment                        = var.environment
  bucket_suffix                      = "data"
  kms_key_arn                        = module.kms.key_arn
  prefixes                           = local.data_prefixes
  force_destroy                      = var.force_destroy_buckets
  enable_lifecycle_rules             = var.enable_lifecycle_rules
  noncurrent_version_expiration_days = var.noncurrent_version_expiration_days
  expire_prefixes = {
    # Rebuilt by the Processing step on every pipeline run.
    "processed/" = var.processed_expiration_days
    # Rejected uploads: keep briefly for debugging.
    "app-uploads/quarantine/" = var.processed_expiration_days
  }
}

module "artifacts_bucket" {
  source                             = "../../modules/storage"
  project                            = var.project
  environment                        = var.environment
  bucket_suffix                      = "artifacts"
  kms_key_arn                        = module.kms.key_arn
  prefixes                           = local.artifacts_prefixes
  force_destroy                      = var.force_destroy_buckets
  enable_lifecycle_rules             = var.enable_lifecycle_rules
  noncurrent_version_expiration_days = var.noncurrent_version_expiration_days
  expire_prefixes = {
    # Intermediate pipeline step outputs; models/ is kept.
    "pipeline/" = var.processed_expiration_days
  }
}

module "iam" {
  source               = "../../modules/iam"
  project              = var.project
  environment          = var.environment
  data_bucket_arn      = module.data_bucket.bucket_arn
  artifacts_bucket_arn = module.artifacts_bucket.bucket_arn
  kms_key_arn          = module.kms.key_arn
}

module "ml_pipeline" {
  source      = "../../modules/ml_pipeline"
  project     = var.project
  environment = var.environment
}

module "model_release" {
  source               = "../../modules/model_release"
  project              = var.project
  environment          = var.environment
  github_repo          = var.github_repo
  model_group_names    = module.ml_pipeline.model_package_group_names
  artifacts_bucket_arn = module.artifacts_bucket.bucket_arn
  kms_key_arn          = module.kms.key_arn
  services_source_dir  = "${path.root}/../../../services"
}

# Created and subscribed by environments/dev-retrain: apply that first.
data "aws_sns_topic" "alerts" {
  name = "${var.project}-${var.environment}-ml-alerts"
}

locals {
  alert_topic_arn = data.aws_sns_topic.alerts.arn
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
  n_min                 = var.trial_n_min
  n_max                 = var.trial_n_max
  p_max                 = var.trial_p_max
  enable_access_logs    = true
  access_log_group_arn  = module.observability.api_access_log_group_arn
}

# Logs to Grafana Loki: every Lambda in this environment, API Gateway access logs, SageMaker
# job logs and SageMaker/Glue state-change events (docs/observability.md).
module "observability" {
  source                         = "../../modules/observability"
  project                        = var.project
  environment                    = var.environment
  services_source_dir            = "${path.root}/../../../services"
  loki_url                       = var.loki_url
  loki_auth_enabled              = var.loki_auth_enabled
  manage_sagemaker_log_groups    = var.manage_sagemaker_log_groups
  grafana_external_id            = var.grafana_external_id
  grafana_aws_account_id         = var.grafana_aws_account_id
  grafana_reader_user            = var.grafana_reader_user
  forwarder_reserved_concurrency = var.forwarder_reserved_concurrency
  log_group_names = concat(
    [for fn in [
      module.ingest_api.ingest_function_name,
      module.ingest_api.trial_admin_function_name,
      module.ingest_api.model_dist_function_name,
      module.ingest_api.model_admin_function_name,
      module.ingest_api.trial_digest_function_name,
      module.model_release.dispatch_function_name,
    ] : "/aws/lambda/${fn}"],
    var.extra_log_group_names,
  )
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
