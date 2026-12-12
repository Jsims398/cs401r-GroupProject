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

output "api_invoke_url" {
  description = "Base URL for the app Settings page (ends with /)"
  value       = module.ingest_api.api_invoke_url
}

output "rest_api_id" {
  description = "REST API id"
  value       = module.ingest_api.rest_api_id
}

output "api_key_value" {
  description = "App API key (sensitive): terraform output -raw api_key_value"
  value       = module.ingest_api.api_key_value
  sensitive   = true
}

output "ingest_function_name" {
  description = "Ingest + label Lambda"
  value       = module.ingest_api.ingest_function_name
}

output "trial_admin_function_name" {
  description = "Trial admin Lambda invoked by the app repo workflows"
  value       = module.ingest_api.trial_admin_function_name
}

output "outcomes_table_name" {
  description = "DynamoDB label outcomes table"
  value       = module.ingest_api.outcomes_table_name
}

output "model_dist_function_name" {
  description = "Model distribution Lambda serving the manifest"
  value       = module.ingest_api.model_dist_function_name
}

output "models_latest_url" {
  description = "Endpoint the app POSTs to for the current model (replace {modality})"
  value       = "${module.ingest_api.api_invoke_url}${module.ingest_api.models_latest_path}"
}

output "trials_table_name" {
  description = "DynamoDB shadow trial tallies table"
  value       = module.ingest_api.trials_table_name
}

output "alert_topic_arn" {
  description = "SNS topic for trial alerts and the daily digest"
  value       = local.alert_topic_arn
}

output "model_admin_function_name" {
  description = "Model admin Lambda (promote / retire / rollback)"
  value       = module.ingest_api.model_admin_function_name
}

output "trial_digest_function_name" {
  description = "Daily trial digest Lambda"
  value       = module.ingest_api.trial_digest_function_name
}

output "loki_auth_secret_arn" {
  description = "Secret for Loki credentials; set its value by hand"
  value       = module.observability.loki_auth_secret_arn
}

output "shipped_log_groups" {
  description = "Log groups shipped to Loki"
  value       = module.observability.shipped_log_groups
}

output "grafana_cloudwatch_role_arn" {
  description = "Paste into Grafana's CloudWatch data source as the Assume Role ARN"
  value       = module.observability.grafana_cloudwatch_role_arn
}

output "grafana_reader_user_name" {
  description = "Create an access key for this IAM user by hand and paste it into Grafana"
  value       = module.observability.grafana_reader_user_name
}
