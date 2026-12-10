variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
}

variable "environment" {
  description = "Deployment environment (local, dev, prod)"
  type        = string
}

variable "data_bucket_arn" {
  description = "ARN of the data bucket (app-uploads/raw and app-uploads/labeled)"
  type        = string
}

variable "data_bucket_name" {
  description = "Name of the data bucket"
  type        = string
}

variable "kms_key_arn" {
  description = "KMS key encrypting the data bucket and the DynamoDB tables"
  type        = string
}

variable "services_source_dir" {
  description = "Path to the services/ folder; zipped as the Lambda code root"
  type        = string
}

variable "alert_topic_arn" {
  description = "SNS topic for shadow trial alerts and the daily digest (<project>-<environment>-ml-alerts)"
  type        = string
}

variable "digest_schedule" {
  description = "EventBridge schedule of the daily trial digest"
  type        = string
  default     = "cron(0 15 * * ? *)"
}

variable "n_min" {
  description = "Labels a trial needs before it can be decided"
  type        = number
  default     = 50
}

variable "n_max" {
  description = "Labels after which a trial without a significant win is retired"
  type        = number
  default     = 200
}

variable "p_max" {
  description = "McNemar p-value below which the shadow is promoted"
  type        = number
  default     = 0.05
}

variable "artifacts_bucket_arn" {
  description = "ARN of the artifacts bucket holding models/<modality>/<version>/"
  type        = string
}

variable "artifacts_bucket_name" {
  description = "Name of the artifacts bucket"
  type        = string
}

variable "presign_expiry_seconds" {
  description = "Lifetime of the presigned model download URL"
  type        = number
  default     = 900

  validation {
    condition     = var.presign_expiry_seconds >= 60 && var.presign_expiry_seconds <= 3600
    error_message = "presign_expiry_seconds must be between 60 and 3600"
  }
}

variable "throttle_rate_limit" {
  description = "API steady-state requests per second (usage plan)"
  type        = number
  default     = 5
}

variable "throttle_burst_limit" {
  description = "API burst requests (usage plan)"
  type        = number
  default     = 10
}

variable "s3_endpoint_url" {
  description = "S3 endpoint the ingest Lambda signs uploads for; empty means the regional AWS endpoint"
  type        = string
  default     = ""
}

variable "enable_pitr" {
  description = "Point-in-time recovery on the DynamoDB tables"
  type        = bool
  default     = true
}

variable "log_retention_days" {
  description = "CloudWatch log retention for the Lambdas"
  type        = number
  default     = 14
}

variable "access_log_group_arn" {
  description = "CloudWatch log group ARN for API Gateway access logs (from the observability module). Used when enable_access_logs is true."
  type        = string
  default     = ""
}

variable "enable_access_logs" {
  description = "Turn on stage access logs (to access_log_group_arn) and per-method metrics. A plain bool so count is known at plan time."
  type        = bool
  default     = false
}
