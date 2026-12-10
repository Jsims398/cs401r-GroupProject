variable "project" {
  description = "Project name"
  type        = string
}

variable "environment" {
  description = "Environment name"
  type        = string
}

variable "data_bucket_name" {
  description = "Data bucket: app uploads in, curated tables and the Feature Store offline store out"
  type        = string
}

variable "artifacts_bucket_name" {
  description = "Artifacts bucket: pipeline evaluations in, Glue job code and Athena results"
  type        = string
}

variable "kms_key_arn" {
  description = "Project KMS key (both buckets, the offline store and Athena results)"
  type        = string
}

variable "ml_engineer_role_name" {
  description = "SageMaker execution role: runs Prepare (PutRecord) and is the feature groups' role"
  type        = string
}

variable "modalities" {
  description = "One feature group per modality"
  type        = list(string)
  default     = ["lung", "heart", "ear", "skin"]
}

variable "feature_spec_path" {
  description = "ml/contracts/features.json: the feature definitions Prepare writes"
  type        = string
}

variable "curate_script_path" {
  description = "ml/glue/curate.py"
  type        = string
}

variable "services_source_dir" {
  description = "services/ (the job imports retrain.feedback for the trigger's label rules)"
  type        = string
}

variable "count_sources" {
  description = "Label truthSource values that count as training data (same as the retrain trigger)"
  type        = list(string)
  default     = ["confirmed", "review"]
}

variable "retrain_threshold" {
  description = "Shown in the label-flow query (the trigger's own setting lives in the dev-retrain stack)"
  type        = number
  default     = 20
}

variable "curate_schedule" {
  description = "When the curation job runs (Glue cron, UTC)"
  type        = string
  default     = "cron(0 7 * * ? *)"
}

variable "athena_bytes_scanned_cutoff" {
  description = "Athena stops any query in the workgroup that would scan more than this (bytes)"
  type        = number
  default     = 1073741824
}
