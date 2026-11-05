variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
}

variable "environment" {
  description = "Deployment environment (local, dev, prod)"
  type        = string
}

variable "data_bucket_arn" {
  description = "ARN of the data bucket (datasets, app uploads, processed)"
  type        = string
}

variable "artifacts_bucket_arn" {
  description = "ARN of the artifacts bucket (models, pipeline outputs, code)"
  type        = string
}

variable "kms_key_arn" {
  description = "ARN of the KMS key that encrypts both buckets"
  type        = string
}

variable "dlc_ecr_account_ids" {
  description = "AWS-owned ECR accounts hosting SageMaker prebuilt images (us-east-1: 763104351884 = Deep Learning Containers incl. PyTorch; 683313688378 = scikit-learn/processing)"
  type        = list(string)
  default     = ["763104351884", "683313688378"]
}
