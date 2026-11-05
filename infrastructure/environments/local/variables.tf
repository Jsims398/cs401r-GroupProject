variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
  default     = "ai-for-life"
}

variable "environment" {
  description = "Deployment environment — fixed to local so names never collide with dev"
  type        = string
  default     = "local"
}

variable "aws_region" {
  description = "Region LocalStack emulates; must match awslocal's default"
  type        = string
  default     = "us-east-1"
}

variable "localstack_endpoint" {
  description = "LocalStack edge URL (docker-compose.yml maps it to port 4566)"
  type        = string
  default     = "http://localhost:4566"
}
