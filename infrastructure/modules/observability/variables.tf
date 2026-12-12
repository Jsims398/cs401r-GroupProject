variable "project" {
  description = "Project name used in resource names"
  type        = string
}

variable "environment" {
  description = "Environment name used in resource names (dev, local)"
  type        = string
}

variable "services_source_dir" {
  description = "Path to the services/ directory that is zipped into the forwarder Lambda"
  type        = string
}

variable "loki_url" {
  description = "Loki base URL (no /loki/api/v1/push). Empty = forwarder runs but drops logs."
  type        = string
  default     = ""
}

variable "loki_auth_enabled" {
  description = "Send credentials from the loki-auth secret (set its value first: {\"username\",\"password\"} or {\"token\"}, optional \"tenant\")"
  type        = bool
  default     = false
}

variable "log_group_names" {
  description = "Existing CloudWatch log groups to ship to Loki (Lambda groups etc.)"
  type        = list(string)
  default     = []
}

variable "sagemaker_log_groups" {
  description = "SageMaker job log groups to ship to Loki"
  type        = list(string)
  default     = ["/aws/sagemaker/TrainingJobs", "/aws/sagemaker/ProcessingJobs"]
}

variable "manage_sagemaker_log_groups" {
  description = "Create the SageMaker log groups (true only if no SageMaker job has ever run in this account/region; otherwise they already exist)"
  type        = bool
  default     = false
}

variable "manage_apigw_account_role" {
  description = "Set the account-level API Gateway CloudWatch Logs role (one per account/region; needed for access logs)"
  type        = bool
  default     = true
}

variable "log_retention_days" {
  description = "Retention for log groups this module creates"
  type        = number
  default     = 30
}
