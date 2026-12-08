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
  description = "AWS-owned ECR accounts hosting SageMaker prebuilt images, keyed by region: [Deep Learning Containers incl. PyTorch, scikit-learn/processing]. Source: sagemaker-python-sdk image_uri_config/{pytorch,sklearn}.json. Add a region here before deploying to it."
  type        = map(list(string))
  default = {
    "us-east-1" = ["763104351884", "683313688378"]
    "us-east-2" = ["763104351884", "257758044811"]
  }
}
