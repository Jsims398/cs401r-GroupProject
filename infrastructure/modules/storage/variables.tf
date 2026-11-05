variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
}

variable "environment" {
  description = "Deployment environment (local, dev, prod)"
  type        = string
}

variable "bucket_suffix" {
  description = "Role of this bucket, inserted into its name (e.g. data, artifacts)"
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9-]+$", var.bucket_suffix))
    error_message = "bucket_suffix may contain only lowercase letters, digits and hyphens."
  }
}

variable "kms_key_arn" {
  description = "ARN of the KMS key used for default server-side encryption"
  type        = string
}

variable "prefixes" {
  description = "Top-level prefixes to create (each must end with /)"
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for p in var.prefixes : endswith(p, "/")])
    error_message = "Every prefix must end with a slash, e.g. \"datasets/\"."
  }
}

variable "force_destroy" {
  description = "Allow terraform destroy to delete a non-empty bucket. Keep false where data matters."
  type        = bool
  default     = false
}

variable "enable_lifecycle_rules" {
  description = "Apply lifecycle rules (prefix expiry, old-version cleanup). False in environments/local."
  type        = bool
  default     = true
}

variable "expire_prefixes" {
  description = "Map of prefix => days after which current objects under it are deleted (for rebuildable data)"
  type        = map(number)
  default     = {}
}

variable "noncurrent_version_expiration_days" {
  description = "Days to keep overwritten/deleted object versions before permanent deletion"
  type        = number
  default     = 30
}
