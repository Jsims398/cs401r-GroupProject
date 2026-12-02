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
