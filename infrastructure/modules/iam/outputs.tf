output "ml_engineer_role_arn" {
  description = "ARN of the MLEngineer SageMaker execution role — used by pipelines, jobs and Studio"
  value       = aws_iam_role.ml_engineer.arn
}

output "ml_engineer_role_name" {
  description = "Name of the MLEngineer role"
  value       = aws_iam_role.ml_engineer.name
}

output "data_uploader_role_arn" {
  description = "ARN of the DataUploader role — assume it before running scripts/upload-*.sh"
  value       = aws_iam_role.data_uploader.arn
}
