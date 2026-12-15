variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
  default     = "ai-for-life"
}

variable "environment" {
  description = "Deployment environment name"
  type        = string
  default     = "dev"
}

variable "aws_region" {
  description = "AWS region for all resources"
  type        = string
  default     = "us-east-2"
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
  default     = "10.0.0.0/16"
}

variable "public_subnet_cidr" {
  description = "CIDR block for the public subnet"
  type        = string
  default     = "10.0.100.0/24"
}

variable "private_subnet_cidr" {
  description = "CIDR block for the private subnet"
  type        = string
  default     = "10.0.1.0/24"
}

variable "availability_zone" {
  description = "Availability Zone for both subnets"
  type        = string
  default     = "us-east-2a"
}

variable "enable_nat_gateway" {
  description = "Create a NAT gateway (~$32/month idle). Not needed for SageMaker training jobs."
  type        = bool
  default     = false
}

variable "enable_lifecycle_rules" {
  description = "Apply S3 lifecycle rules (expire rebuildable prefixes, clean up old versions)"
  type        = bool
  default     = true
}

variable "force_destroy_buckets" {
  description = "Let terraform destroy delete non-empty buckets. Set true only when tearing the project down."
  type        = bool
  default     = false
}

variable "processed_expiration_days" {
  description = "Days before rebuildable data (processed/, pipeline/, quarantine/) is deleted"
  type        = number
  default     = 30
}

variable "noncurrent_version_expiration_days" {
  description = "Days to keep overwritten/deleted object versions"
  type        = number
  default     = 30
}

variable "github_repo" {
  description = "App repository that receives model-release dispatches, as owner/name"
  type        = string
  default     = "Jsims398/cs401r-android-app"
}

variable "trial_n_min" {
  description = "Labels a shadow trial needs before it can be decided"
  type        = number
  default     = 50
}

variable "trial_n_max" {
  description = "Labels after which a trial without a significant win is retired"
  type        = number
  default     = 200
}

variable "trial_p_max" {
  description = "McNemar p-value below which the shadow model is promoted"
  type        = number
  default     = 0.05
}

variable "loki_url" {
  description = "Grafana Loki base URL for log shipping (no /loki/api/v1/push). Empty = logs are not shipped."
  type        = string
  default     = ""
}

variable "loki_auth_enabled" {
  description = "Send the credentials stored in the <prefix>/loki-auth secret with each push"
  type        = bool
  default     = false
}

variable "manage_sagemaker_log_groups" {
  description = "Create /aws/sagemaker/{TrainingJobs,ProcessingJobs}; leave false if any SageMaker job has already run in this region"
  type        = bool
  default     = false
}

variable "extra_log_group_names" {
  description = "More existing log groups to ship, e.g. dev-retrain Lambdas and Glue job logs"
  type        = list(string)
  default     = []
}

variable "forwarder_reserved_concurrency" {
  description = "Reserved concurrency for the log forwarder (e.g. 2); null = none. Needs the account Lambda concurrency quota above 10 first."
  type        = number
  default     = null
}

variable "grafana_external_id" {
  description = "External ID from the Grafana CloudWatch data source; empty = no Grafana read role"
  type        = string
  default     = ""
}

variable "grafana_aws_account_id" {
  description = "Grafana Cloud's AWS account ID shown on the CloudWatch data source Settings tab"
  type        = string
  default     = "008923505280"
}

variable "grafana_reader_user" {
  description = "Create a read-only IAM user for Grafana's CloudWatch data source (access-key auth)"
  type        = bool
  default     = false
}
