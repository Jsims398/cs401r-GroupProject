# ── environments/dev-data ────────────────────────────────────────────────────
# Feature Store, Glue and Athena for the dev account's ML data (docs/architecture.md §16), as its
# own stack for the same reason as dev-retrain: environments/dev's deployed state also holds
# resources from a branch that is not merged yet, so applying dev from here would remove them.
# This stack only ADDS resources and looks up the buckets, key and MLEngineer role by name.

locals {
  prefix   = "${var.project}-${var.environment}"
  repo_dir = "${path.root}/../../.."
}

data "aws_caller_identity" "current" {}

data "aws_kms_alias" "project" {
  name = "alias/${local.prefix}"
}

data "aws_s3_bucket" "data" {
  bucket = "${local.prefix}-data-${data.aws_caller_identity.current.account_id}"
}

data "aws_s3_bucket" "artifacts" {
  bucket = "${local.prefix}-artifacts-${data.aws_caller_identity.current.account_id}"
}

module "data_catalog" {
  source                = "../../modules/data_catalog"
  project               = var.project
  environment           = var.environment
  data_bucket_name      = data.aws_s3_bucket.data.bucket
  artifacts_bucket_name = data.aws_s3_bucket.artifacts.bucket
  kms_key_arn           = data.aws_kms_alias.project.target_key_arn
  ml_engineer_role_name = "${local.prefix}-MLEngineer"
  feature_spec_path     = "${local.repo_dir}/ml/contracts/features.json"
  curate_script_path    = "${local.repo_dir}/ml/glue/curate.py"
  services_source_dir   = "${local.repo_dir}/services"
  count_sources         = var.count_sources
  retrain_threshold     = var.retrain_threshold
}
