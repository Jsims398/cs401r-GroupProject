variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
}

variable "environment" {
  description = "Deployment environment (local, dev, prod)"
  type        = string
}

variable "github_repo" {
  description = "App repository that receives model-release dispatches, as owner/name"
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repo))
    error_message = "github_repo must look like owner/name."
  }
}

variable "model_group_names" {
  description = "SageMaker model package groups whose PendingManualApproval packages trigger a dispatch"
  type        = list(string)
}

variable "artifacts_bucket_arn" {
  description = "ARN of the artifacts bucket holding models/<modality>/<version>/"
  type        = string
}

variable "kms_key_arn" {
  description = "ARN of the KMS key encrypting the artifacts bucket"
  type        = string
}

variable "services_source_dir" {
  description = "Path to the services/ folder; zipped as the Lambda code root"
  type        = string
}

variable "enable_github_oidc" {
  description = "Create the GitHub Actions OIDC provider and the GitHubModelRelease role"
  type        = bool
  default     = true
}

variable "github_api_url" {
  description = "GitHub API base URL (a local stub on LocalStack)"
  type        = string
  default     = "https://api.github.com"
}

variable "log_retention_days" {
  description = "CloudWatch log retention for the dispatch Lambda"
  type        = number
  default     = 14
}

variable "github_oidc_subjects" {
  description = "OIDC sub claims allowed to assume the GitHub role; null = default branch main + pull_request"
  type        = list(string)
  default     = null
}
