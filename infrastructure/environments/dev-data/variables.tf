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
  description = "Environment whose buckets, key and role this stack uses"
  type        = string
  default     = "dev"
}

variable "count_sources" {
  description = "Label truthSource values that count as training data (keep equal to dev-retrain's)"
  type        = list(string)
  default     = ["confirmed", "review"]
}

variable "retrain_threshold" {
  description = "dev-retrain's threshold, shown in the label-flow query"
  type        = number
  default     = 20
}
