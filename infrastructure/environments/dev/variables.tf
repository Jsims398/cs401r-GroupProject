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
  default     = "us-east-1"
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
  default     = "us-east-1a"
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
