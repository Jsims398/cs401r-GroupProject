output "glue_database" {
  description = "Glue Data Catalog database holding the feature-store and curated tables"
  value       = aws_glue_catalog_database.ml.name
}

output "feature_groups" {
  description = "Feature group name per modality"
  value       = { for m, g in aws_sagemaker_feature_group.samples : m => g.feature_group_name }
}

output "feature_store_tables" {
  description = "Glue table of each feature group's offline store"
  value       = { for m, g in local.feature_groups : m => "${local.database}.${g.table}" }
}

output "curate_job_name" {
  description = "Glue job that writes app_labels and model_evaluations"
  value       = aws_glue_job.curate.name
}

output "athena_workgroup" {
  description = "Athena workgroup for these tables (results encrypted, scan cap per query)"
  value       = aws_athena_workgroup.ml.name
}
