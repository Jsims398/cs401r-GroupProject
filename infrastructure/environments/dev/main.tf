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
