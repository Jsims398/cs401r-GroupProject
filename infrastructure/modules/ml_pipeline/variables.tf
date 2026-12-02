variable "project" {
  description = "Project name, used as the first element of every resource name"
  type        = string
}

variable "environment" {
  description = "Deployment environment (dev, prod). Not used on LocalStack: SageMaker is not in Community."
  type        = string
}

variable "modalities" {
  description = "One model package group is created per modality"
  type        = list(string)
  default     = ["heart", "lung", "ear", "skin"]
}
