output "model_package_group_names" {
  description = "Model package group names, one per modality"
  value       = [for m in var.modalities : aws_sagemaker_model_package_group.this[m].model_package_group_name]
}

output "model_package_group_arns" {
  description = "Model package group ARNs, one per modality"
  value       = [for m in var.modalities : aws_sagemaker_model_package_group.this[m].arn]
}
