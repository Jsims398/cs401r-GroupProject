output "api_access_log_group_arn" {
  description = "Log group for API Gateway access logs (pass to ingest_api). Available only after the account log role is set."
  value       = aws_cloudwatch_log_group.api_access.arn
  depends_on  = [aws_api_gateway_account.this]
}

output "forwarder_function_name" {
  description = "Log-forwarder Lambda name"
  value       = aws_lambda_function.forwarder.function_name
}

output "loki_auth_secret_arn" {
  description = "Secret to hold Loki credentials (set its value by hand)"
  value       = aws_secretsmanager_secret.loki_auth.arn
}

output "shipped_log_groups" {
  description = "Log groups subscribed to the Loki forwarder"
  value       = sort(tolist(local.shipped))
}

output "grafana_cloudwatch_role_arn" {
  description = "Role ARN to paste into the Grafana CloudWatch data source (Assume Role ARN); empty when grafana_external_id is unset"
  value       = try(aws_iam_role.grafana_cloudwatch[0].arn, "")
}

output "grafana_reader_user_name" {
  description = "IAM user to create an access key for (Grafana 'Access & secret key'); empty when grafana_reader_user is false"
  value       = try(aws_iam_user.grafana_reader[0].name, "")
}
