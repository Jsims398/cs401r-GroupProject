variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
}

variable "environment" {
  description = "Deployment environment (dev, prod)"
  type        = string
}

variable "data_bucket_name" {
  description = "Data bucket: app-uploads/ (read) and datasets/<modality>/app_feedback/ (write)"
  type        = string
}

variable "artifacts_bucket_name" {
  description = "Artifacts bucket: models/<modality>/ (read model.tar.gz, write bundles and current.json)"
  type        = string
}

variable "kms_key_arn" {
  description = "KMS key both buckets are encrypted with"
  type        = string
}

variable "services_source_dir" {
  description = "Path to services/ (packaged as the Lambda zip)"
  type        = string
}

variable "modalities" {
  description = "Modalities to retrain; pipelines and model package groups are <project>-<environment>-<modality>"
  type        = list(string)
  default     = ["heart", "lung", "ear", "skin"]
}

variable "retrain_threshold" {
  description = "New labelled exams per modality that start a retraining run"
  type        = number
  default     = 20
}

variable "count_sources" {
  description = "Label truthSource values that count as training data (services/ingest accepts confirmed and review)"
  type        = list(string)
  default     = ["confirmed", "review"]
}

variable "check_schedule" {
  description = "How often the trigger counts new labels (EventBridge schedule expression)"
  type        = string
  default     = "rate(1 hour)"
}

variable "start_pipelines" {
  description = "false = the trigger only reports what it would start"
  type        = bool
  default     = true
}

variable "publish_mode" {
  description = "shadow = stage the bundle and start a shadow trial via the model-admin Lambda; pointer = an approved model replaces models/<modality>/current.json; stage = upload the bundle only; off = report only"
  type        = string
  default     = "shadow"

  validation {
    condition     = contains(["shadow", "pointer", "stage", "off"], var.publish_mode)
    error_message = "publish_mode must be shadow, pointer, stage or off."
  }
}

variable "model_admin_function_name" {
  description = "Name of the model-admin Lambda (environments/dev) that publish_mode = shadow invokes"
  type        = string
}

variable "alert_emails" {
  description = "Addresses subscribed to the alerts topic (each must confirm by email). Set in terraform.tfvars, never in git."
  type        = list(string)
  default     = []
}

variable "log_retention_days" {
  description = "CloudWatch log retention for both Lambdas"
  type        = number
  default     = 30
}
