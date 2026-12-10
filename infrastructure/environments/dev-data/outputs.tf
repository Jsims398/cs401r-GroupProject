output "glue_database" {
  description = "Glue Data Catalog database"
  value       = module.data_catalog.glue_database
}

output "feature_groups" {
  description = "Feature group per modality (Prepare writes one record per sample)"
  value       = module.data_catalog.feature_groups
}

output "feature_store_tables" {
  description = "Offline store table per modality"
  value       = module.data_catalog.feature_store_tables
}

output "curate_job_name" {
  description = "Glue curation job"
  value       = module.data_catalog.curate_job_name
}

output "athena_workgroup" {
  description = "Athena workgroup with the saved queries"
  value       = module.data_catalog.athena_workgroup
}
