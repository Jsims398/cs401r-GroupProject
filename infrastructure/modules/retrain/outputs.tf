output "alerts_topic_arn" {
  description = "SNS topic for retraining, pipeline-failure and publish alerts"
  value       = aws_sns_topic.alerts.arn
}

output "trigger_function_name" {
  description = "Hourly Lambda that starts retraining"
  value       = aws_lambda_function.trigger.function_name
}

output "publish_function_name" {
  description = "Lambda that publishes Approved models to phones"
  value       = aws_lambda_function.publish.function_name
}

output "trigger_role_arn" {
  description = "Role of the trigger Lambda"
  value       = aws_iam_role.trigger.arn
}

output "publish_role_arn" {
  description = "Role of the publish Lambda"
  value       = aws_iam_role.publish.arn
}
