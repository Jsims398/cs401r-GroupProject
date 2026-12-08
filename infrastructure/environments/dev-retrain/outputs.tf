output "alerts_topic_arn" {
  description = "SNS topic for retraining, pipeline-failure and publish alerts"
  value       = module.retrain.alerts_topic_arn
}

output "trigger_function_name" {
  description = "Hourly Lambda that starts retraining"
  value       = module.retrain.trigger_function_name
}

output "publish_function_name" {
  description = "Lambda that publishes Approved models to phones"
  value       = module.retrain.publish_function_name
}
