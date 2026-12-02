output "dispatch_function_name" {
  description = "Name of the model-release dispatch Lambda"
  value       = aws_lambda_function.dispatch.function_name
}

output "dispatch_token_secret_arn" {
  description = "Secrets Manager secret to put the GitHub token in (created empty)"
  value       = aws_secretsmanager_secret.github_token.arn
}

output "event_rule_name" {
  description = "EventBridge rule matching pending model packages"
  value       = aws_cloudwatch_event_rule.pending_model.name
}

output "event_pattern" {
  description = "Event pattern of the rule, for local test-event-pattern checks"
  value       = aws_cloudwatch_event_rule.pending_model.event_pattern
}

output "github_role_arn" {
  description = "Role GitHub Actions assume via OIDC; null when enable_github_oidc is false"
  value       = var.enable_github_oidc ? aws_iam_role.github[0].arn : null
}

output "github_role_name" {
  description = "Name of the GitHub Actions role; null when enable_github_oidc is false"
  value       = var.enable_github_oidc ? aws_iam_role.github[0].name : null
}
