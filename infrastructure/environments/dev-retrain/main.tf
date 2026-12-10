# ── environments/dev-retrain ─────────────────────────────────────────────────
# Automatic retraining (docs/architecture.md §15) for the dev account, as its own stack.
#
# Why separate from environments/dev: dev's deployed state also holds resources from a branch that
# is not merged yet (model distribution). Applying dev from here would remove them. This stack only
# ADDS resources and looks up the existing buckets and key by name. Once the branches are merged,
# it can move into dev with `terraform state mv` (see docs/retrain-runbook.md).

locals {
  prefix = "${var.project}-${var.environment}"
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

module "retrain" {
  source                    = "../../modules/retrain"
  project                   = var.project
  environment               = var.environment
  data_bucket_name          = data.aws_s3_bucket.data.bucket
  artifacts_bucket_name     = data.aws_s3_bucket.artifacts.bucket
  kms_key_arn               = data.aws_kms_alias.project.target_key_arn
  services_source_dir       = "${path.root}/../../../services"
  retrain_threshold         = var.retrain_threshold
  count_sources             = var.count_sources
  start_pipelines           = var.start_pipelines
  publish_mode              = var.publish_mode
  model_admin_function_name = coalesce(var.model_admin_function_name, "${local.prefix}-model-admin")
  alert_emails              = var.alert_emails
}
