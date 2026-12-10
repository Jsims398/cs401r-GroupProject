variable "aws_region" {
  description = "AWS region (the organization only allows us-east-2)"
  type        = string
  default     = "us-east-2"
}

variable "project" {
  description = "Project name"
  type        = string
  default     = "ai-for-life"
}

variable "environment" {
  description = "Environment whose buckets, key and model groups this stack uses"
  type        = string
  default     = "dev"
}

variable "retrain_threshold" {
  description = "New labelled exams per modality that start a retraining run"
  type        = number
  default     = 20
}

variable "count_sources" {
  description = "Label truthSource values that count as training data"
  type        = list(string)
  default     = ["confirmed", "review"]
}

variable "start_pipelines" {
  description = "false = the trigger only reports what it would start"
  type        = bool
  default     = true
}

variable "publish_mode" {
  description = "pointer | stage | off (see modules/retrain)"
  type        = string
  default     = "pointer"
}

variable "alert_emails" {
  description = "Alert subscribers. Put them in terraform.tfvars (gitignored), never in git."
  type        = list(string)
  default     = []
}
