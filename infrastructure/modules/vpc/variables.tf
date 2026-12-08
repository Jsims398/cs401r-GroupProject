variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
}

variable "environment" {
  description = "Deployment environment (local, dev, prod)"
  type        = string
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
  description = "Create a NAT gateway so the private subnet can reach the internet (~$32/month idle). Off by default."
  type        = bool
  default     = false
}

variable "enable_s3_endpoint" {
  description = "Create a free S3 gateway endpoint on the private route table"
  type        = bool
  default     = true
}
