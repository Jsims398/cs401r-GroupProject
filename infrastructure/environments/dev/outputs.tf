output "vpc_id" {
  description = "ID of the VPC"
  value       = module.vpc.vpc_id
}

output "public_subnet_id" {
  description = "ID of the public subnet"
  value       = module.vpc.public_subnet_id
}

output "private_subnet_id" {
  description = "ID of the private subnet"
  value       = module.vpc.private_subnet_id
}

output "security_group_id" {
  description = "ID of the SageMaker security group"
  value       = module.vpc.security_group_id
}

output "kms_key_arn" {
  description = "ARN of the KMS key encrypting both buckets"
  value       = module.kms.key_arn
}

output "data_bucket_name" {
  description = "Data bucket: datasets/, app-uploads/, processed/"
  value       = module.data_bucket.bucket_name
}

output "artifacts_bucket_name" {
  description = "Artifacts bucket: models/, pipeline/, code/"
  value       = module.artifacts_bucket.bucket_name
}

output "ml_engineer_role_arn" {
  description = "SageMaker execution role ARN (pass to training jobs / pipelines)"
  value       = module.iam.ml_engineer_role_arn
}

output "data_uploader_role_arn" {
  description = "Role to assume before running scripts/upload-*.sh"
  value       = module.iam.data_uploader_role_arn
}

output "dispatch_function_name" {
  description = "Model-release dispatch Lambda"
  value       = module.model_release.dispatch_function_name
}

output "dispatch_token_secret_arn" {
  description = "Secret to put the GitHub token in (created empty)"
  value       = module.model_release.dispatch_token_secret_arn
}

output "event_rule_name" {
  description = "EventBridge rule matching pending model packages"
  value       = module.model_release.event_rule_name
}

output "event_pattern" {
  description = "Event pattern of the pending-model rule"
  value       = module.model_release.event_pattern
}

output "github_role_arn" {
  description = "Role GitHub Actions assume via OIDC (null when disabled)"
  value       = module.model_release.github_role_arn
}
