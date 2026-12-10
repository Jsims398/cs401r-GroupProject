output "api_invoke_url" {
  description = "Base URL the app uses (ends with /)"
  value       = "${aws_api_gateway_stage.v1.invoke_url}/"
}

output "rest_api_id" {
  description = "REST API id (LocalStack URLs are built from it)"
  value       = aws_api_gateway_rest_api.this.id
}

output "api_key_id" {
  description = "Id of the app API key"
  value       = aws_api_gateway_api_key.app.id
}

output "api_key_value" {
  description = "App API key value (enter it in the app Settings page)"
  value       = aws_api_gateway_api_key.app.value
  sensitive   = true
}

output "ingest_function_name" {
  description = "Ingest + label Lambda"
  value       = aws_lambda_function.ingest.function_name
}

output "trial_admin_function_name" {
  description = "Trial admin Lambda invoked by the app repo workflows"
  value       = aws_lambda_function.admin.function_name
}

output "trial_admin_function_arn" {
  description = "ARN of the trial admin Lambda"
  value       = aws_lambda_function.admin.arn
}

output "outcomes_table_name" {
  description = "DynamoDB table of label outcomes"
  value       = aws_dynamodb_table.outcomes.name
}

output "trials_table_name" {
  description = "DynamoDB table of shadow trial tallies"
  value       = aws_dynamodb_table.trials.name
}

output "model_dist_function_name" {
  description = "Model distribution Lambda (serves the model manifest)"
  value       = aws_lambda_function.model_dist.function_name
}

output "models_latest_path" {
  description = "Route the app calls: POST {api_invoke_url} + models/{modality}/latest"
  value       = "models/{modality}/latest"
}

output "model_admin_function_name" {
  description = "Model admin Lambda (promote / retire / rollback)"
  value       = aws_lambda_function.model_admin.function_name
}

output "model_admin_function_arn" {
  description = "ARN of the model admin Lambda"
  value       = aws_lambda_function.model_admin.arn
}

output "trial_digest_function_name" {
  description = "Daily trial digest Lambda"
  value       = aws_lambda_function.digest.function_name
}
