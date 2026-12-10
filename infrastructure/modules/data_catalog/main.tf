# ── modules/data_catalog ─────────────────────────────────────────────────────
# Feature Store, Glue and Athena for the ML data (docs/architecture.md §16):
#
#   Feature Store  <prefix>-<m>-samples: one record per sample per pipeline Prepare run (sample, patient
#                  group, split, label, dataset version, execution, code version + quality features).
#                  Offline store only (nothing serves features online: the phone computes its own input),
#                  in s3://<data>/feature-store/, KMS-encrypted, with a Glue table per group.
#   Glue job       <prefix>-curate (Python shell, 1/16 DPU, daily): app labels and pipeline evaluations,
#                  raw JSON in S3 -> Parquet tables app_labels and model_evaluations under s3://<data>/curated/.
#   Glue catalog   database <prefix>_ml: the four feature-store tables and the two curated tables
#                  (partition projection: no crawler).
#   Athena         workgroup <prefix>-ml, results KMS-encrypted, a scan cap per query, saved queries.
#
# Nothing here copies data out of the two buckets: curated tables, feature store and query results
# all stay in this account under the project key.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

data "aws_iam_role" "ml_engineer" {
  name = var.ml_engineer_role_name
}

locals {
  prefix   = "${var.project}-${var.environment}"
  account  = data.aws_caller_identity.current.account_id
  region   = data.aws_region.current.name
  database = replace("${local.prefix}_ml", "-", "_")
  data_arn = "arn:aws:s3:::${var.data_bucket_name}"
  art_arn  = "arn:aws:s3:::${var.artifacts_bucket_name}"

  # The same file Prepare reads (ml/processing/features.py): records and groups always agree.
  spec = jsondecode(file(var.feature_spec_path))
  feature_groups = { for m in var.modalities : m => {
    name     = "${local.prefix}-${m}-samples"
    table    = "${m}_samples"
    features = concat(local.spec.common, local.spec[local.spec.kinds[m]])
    quality  = [for f in local.spec[local.spec.kinds[m]] : f[0]]
  } }
  feature_group_arns = [for g in local.feature_groups : "arn:aws:sagemaker:${local.region}:${local.account}:feature-group/${g.name}"]

  # Columns of the curated tables; ml/glue/curate.py writes the same (tests/ml/test_curate.py checks).
  curated_tables = {
    app_labels = [
      ["exam_id", "string"],
      ["truth_label", "string"],
      ["truth_source", "string"],
      ["reviewer_id", "string"],
      ["labeled_at", "timestamp"],
      ["model_version", "string"],
      ["current_label", "string"],
      ["shadow_model_version", "string"],
      ["shadow_label", "string"],
      ["usable", "boolean"],
      ["skip_reason", "string"],
      ["split", "string"],
      ["exam_complete", "boolean"],
      ["input_files", "int"],
      ["current_correct", "boolean"],
      ["shadow_correct", "boolean"],
      ["label_key", "string"],
      ["curated_at", "timestamp"]
    ]
    model_evaluations = [
      ["execution_id", "string"],
      ["evaluated_at", "timestamp"],
      ["quick", "boolean"],
      ["primary_metric", "string"],
      ["candidate_primary", "double"],
      ["champion_primary", "double"],
      ["diff", "double"],
      ["diff_ci_low", "double"],
      ["diff_ci_high", "double"],
      ["gate_passed", "boolean"],
      ["gate_reasons", "string"],
      ["parity_ok", "boolean"],
      ["parity_max_abs_diff", "double"],
      ["champion_version", "int"],
      ["champion_release", "string"],
      ["test_n", "int"],
      ["champion_test_overlap_possible", "boolean"],
      ["candidate_metrics", "string"],
      ["champion_metrics", "string"],
      ["data_sources", "string"],
      ["evaluation_key", "string"],
      ["curated_at", "timestamp"]
    ]
  }
  curated_descriptions = {
    app_labels        = "One row per clinician label, usable for training or not (the retrain trigger's rules), with live and shadow model correctness. Written by the ${local.prefix}-curate Glue job."
    model_evaluations = "One row per training pipeline evaluation: candidate vs champion on the primary metric, its 95% CI, the gate. Written by the ${local.prefix}-curate Glue job."
  }
}

# ═════════════════════════════════════════════════════════════════════════════
# Glue Data Catalog
# ═════════════════════════════════════════════════════════════════════════════

resource "aws_glue_catalog_database" "ml" {
  name        = local.database
  description = "DxAI ML data: Feature Store sample tables, curated app labels and pipeline evaluations (architecture.md section 16)"
}

resource "aws_glue_catalog_table" "curated" {
  for_each      = local.curated_tables
  name          = each.key
  database_name = aws_glue_catalog_database.ml.name
  description   = local.curated_descriptions[each.key]
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    classification               = "parquet"
    "projection.enabled"         = "true"
    "projection.modality.type"   = "enum"
    "projection.modality.values" = join(",", var.modalities)
    "storage.location.template"  = "s3://${var.data_bucket_name}/curated/${each.key}/modality=$${modality}/"
  }

  partition_keys {
    name = "modality"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${var.data_bucket_name}/curated/${each.key}/"
    input_format  = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"

    ser_de_info {
      serialization_library = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
    }

    dynamic "columns" {
      for_each = each.value
      content {
        name = columns.value[0]
        type = columns.value[1]
      }
    }
  }
}

# ═════════════════════════════════════════════════════════════════════════════
# Feature Store (offline only)
# ═════════════════════════════════════════════════════════════════════════════

# MLEngineer is the feature groups' role (Feature Store writes the offline store as it) and the role
# Prepare runs as (PutRecord). Added here as an inline policy so environments/dev stays untouched.
resource "aws_iam_role_policy" "feature_store" {
  name = "feature-store"
  role = data.aws_iam_role.ml_engineer.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "PutSampleRecords"
        Effect   = "Allow"
        Action   = ["sagemaker:PutRecord", "sagemaker:DescribeFeatureGroup"]
        Resource = local.feature_group_arns
      },
      {
        Sid      = "WriteOfflineStore"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:PutObjectAcl", "s3:GetObject"]
        Resource = "${local.data_arn}/feature-store/*"
      },
      {
        Sid      = "OfflineStoreBucket"
        Effect   = "Allow"
        Action   = ["s3:GetBucketAcl"]
        Resource = local.data_arn
      },
      {
        Sid      = "EncryptOfflineStore"
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
        Resource = var.kms_key_arn
      },
      {
        Sid    = "OfflineStoreTables"
        Effect = "Allow"
        Action = ["glue:GetDatabase", "glue:GetTable", "glue:CreateTable", "glue:UpdateTable",
        "glue:GetPartitions", "glue:BatchCreatePartition"]
        Resource = concat(
          ["arn:aws:glue:${local.region}:${local.account}:catalog",
          "arn:aws:glue:${local.region}:${local.account}:database/${local.database}"],
          [for g in local.feature_groups : "arn:aws:glue:${local.region}:${local.account}:table/${local.database}/${g.table}"]
        )
      }
    ]
  })
}

resource "aws_sagemaker_feature_group" "samples" {
  for_each                       = local.feature_groups
  feature_group_name             = each.value.name
  description                    = "One record per ${each.key} sample per Prepare run: lineage and quality features (ml/contracts/features.json)"
  record_identifier_feature_name = local.spec.record_identifier
  event_time_feature_name        = local.spec.event_time
  role_arn                       = data.aws_iam_role.ml_engineer.arn

  dynamic "feature_definition" {
    for_each = each.value.features
    content {
      feature_name = feature_definition.value[0]
      feature_type = feature_definition.value[1]
    }
  }

  offline_store_config {
    disable_glue_table_creation = false

    s3_storage_config {
      s3_uri     = "s3://${var.data_bucket_name}/feature-store"
      kms_key_id = var.kms_key_arn
    }

    data_catalog_config {
      catalog    = "AwsDataCatalog"
      database   = aws_glue_catalog_database.ml.name
      table_name = each.value.table
    }
  }

  depends_on = [aws_iam_role_policy.feature_store]
}

# ═════════════════════════════════════════════════════════════════════════════
# Glue curation job
# ═════════════════════════════════════════════════════════════════════════════

resource "aws_s3_object" "curate_script" {
  bucket      = var.artifacts_bucket_name
  key         = "code/glue/curate.py"
  source      = var.curate_script_path
  source_hash = filemd5(var.curate_script_path)
}

# feedback.parse_label and friends, so the job applies the retrain trigger's exact rules.
data "archive_file" "services" {
  type        = "zip"
  source_dir  = var.services_source_dir
  output_path = "${path.module}/.build/${local.prefix}-glue-services.zip"
  excludes    = ["**/__pycache__/**", "requirements-dev.txt"]
}

resource "aws_s3_object" "services" {
  bucket      = var.artifacts_bucket_name
  key         = "code/glue/services.zip"
  source      = data.archive_file.services.output_path
  source_hash = data.archive_file.services.output_md5
}

resource "aws_iam_role" "curate" {
  name = "${local.prefix}-GlueCurate"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "glue.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "curate" {
  name = "curate"
  role = aws_iam_role.curate.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListLabelsAndExams"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = local.data_arn
        Condition = { StringLike = { "s3:prefix" = ["app-uploads/labeled/*", "app-uploads/raw/*"] } }
      },
      {
        Sid      = "ReadLabels"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${local.data_arn}/app-uploads/labeled/*"
      },
      {
        Sid      = "WriteCuratedTables"
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = "${local.data_arn}/curated/*"
      },
      {
        Sid       = "ListEvaluations"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = local.art_arn
        Condition = { StringLike = { "s3:prefix" = ["models/*"] } }
      },
      {
        Sid      = "ReadEvaluationsAndJobCode"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = ["${local.art_arn}/models/*/runs/*/evaluation/*", "${local.art_arn}/code/glue/*"]
      },
      {
        Sid      = "UseProjectKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = var.kms_key_arn
      },
      {
        Sid      = "JobLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "arn:aws:logs:${local.region}:${local.account}:log-group:/aws-glue/*"
      }
    ]
  })
}

resource "aws_glue_job" "curate" {
  name         = "${local.prefix}-curate"
  description  = "App labels and pipeline evaluations: raw JSON in S3 -> Parquet tables app_labels and model_evaluations (architecture.md section 16)"
  role_arn     = aws_iam_role.curate.arn
  glue_version = "3.0"
  max_capacity = 0.0625
  timeout      = 15
  max_retries  = 0

  command {
    name            = "pythonshell"
    python_version  = "3.9"
    script_location = "s3://${var.artifacts_bucket_name}/${aws_s3_object.curate_script.key}"
  }

  default_arguments = {
    "--job-language"     = "python"
    "library-set"        = "analytics"
    "--SERVICES_ZIP"     = "s3://${var.artifacts_bucket_name}/${aws_s3_object.services.key}"
    "--DATA_BUCKET"      = var.data_bucket_name
    "--ARTIFACTS_BUCKET" = var.artifacts_bucket_name
    "--MODALITIES"       = join(",", var.modalities)
    "--COUNT_SOURCES"    = join(",", var.count_sources)
  }

  execution_property {
    max_concurrent_runs = 1
  }
}

resource "aws_glue_trigger" "curate_daily" {
  name     = "${local.prefix}-curate-daily"
  type     = "SCHEDULED"
  schedule = var.curate_schedule

  actions {
    job_name = aws_glue_job.curate.name
  }
}

# ═════════════════════════════════════════════════════════════════════════════
# Athena
# ═════════════════════════════════════════════════════════════════════════════

resource "aws_athena_workgroup" "ml" {
  name          = "${local.prefix}-ml"
  description   = "Queries over the DxAI ML catalog (${local.database})"
  force_destroy = true

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.athena_bytes_scanned_cutoff

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }

    result_configuration {
      output_location = "s3://${var.artifacts_bucket_name}/athena-results/"
      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }
}

resource "aws_athena_named_query" "training_set" {
  for_each    = local.feature_groups
  name        = "${each.key}-training-set-of-a-run"
  description = "Which ${each.key} samples a pipeline run used, by split, source, dataset version and label"
  workgroup   = aws_athena_workgroup.ml.id
  database    = aws_glue_catalog_database.ml.name
  query       = <<-SQL
    -- What a pipeline run prepared, trained and tested on. Replace EXECUTION_ID with the run's execution
    -- ID: the end of the model package's pipeline_execution_arn, or any ID from the second query.
    SELECT split, source, source_version, label,
           count(*) AS samples, count(DISTINCT group_id) AS groups
    FROM "${local.database}"."${each.value.table}"
    WHERE pipeline_execution_id = 'EXECUTION_ID' AND NOT is_deleted
    GROUP BY 1, 2, 3, 4
    ORDER BY 1, 2, 4;

    -- Runs recorded so far:
    -- SELECT pipeline_execution_id, min(event_time) AS prepared_at, max(quick) AS quick, count(*) AS samples
    -- FROM "${local.database}"."${each.value.table}" GROUP BY 1 ORDER BY 2 DESC;
  SQL
}

resource "aws_athena_named_query" "field_drift" {
  for_each    = local.feature_groups
  name        = "${each.key}-app-vs-training-drift"
  description = "Do ${each.key} samples from the app look like the training data? Per quality feature, newest full run"
  workgroup   = aws_athena_workgroup.ml.id
  database    = aws_glue_catalog_database.ml.name
  query       = <<-SQL
    -- App samples (train + field_test) vs the public training split, per quality feature, in the newest
    -- full (non-Quick) run. standardized_difference = (app mean - training mean) / training sd:
    -- above about 0.5 either way, the app's data differs enough from training to check before trusting
    -- the model's numbers. app_n is empty until the app's labelled exams are in a snapshot.
    WITH run AS (
      SELECT pipeline_execution_id FROM "${local.database}"."${each.value.table}"
      WHERE quick = 0 AND NOT is_deleted ORDER BY event_time DESC LIMIT 1
    ),
    v AS (
      SELECT IF(source = 'app_feedback', 'app', 'training') AS origin, f.feature, f.value
      FROM "${local.database}"."${each.value.table}"
      CROSS JOIN UNNEST(
        ARRAY[${join(", ", [for n in each.value.quality : "'${n}'"])}],
        ARRAY[${join(", ", [for n in each.value.quality : "CAST(${n} AS double)"])}]
      ) AS f(feature, value)
      WHERE pipeline_execution_id IN (SELECT pipeline_execution_id FROM run) AND NOT is_deleted
        AND (source = 'app_feedback' OR split = 'train')
    ),
    g AS (
      SELECT feature, origin, count(*) AS n, avg(value) AS mean, stddev_samp(value) AS sd
      FROM v GROUP BY 1, 2
    )
    SELECT t.feature, t.n AS training_n, a.n AS app_n,
           round(t.mean, 4) AS training_mean, round(a.mean, 4) AS app_mean,
           round((a.mean - t.mean) / NULLIF(t.sd, 0), 3) AS standardized_difference
    FROM g t LEFT JOIN g a ON a.feature = t.feature AND a.origin = 'app'
    WHERE t.origin = 'training'
    ORDER BY abs((a.mean - t.mean) / NULLIF(t.sd, 0)) DESC NULLS LAST, t.feature;
  SQL
}

resource "aws_athena_named_query" "field_accuracy" {
  name        = "app-field-accuracy"
  description = "Live and shadow model accuracy on clinician labels, by modality, model version and week"
  workgroup   = aws_athena_workgroup.ml.id
  database    = aws_glue_catalog_database.ml.name
  query       = <<-SQL
    -- How often the live model (and the shadow model, when one ran) agreed with the clinician.
    -- Only labels the retrain trigger would use. Refreshed daily by the ${local.prefix}-curate Glue job.
    SELECT modality, model_version, date_trunc('week', labeled_at) AS week, count(*) AS labels,
           round(avg(CASE WHEN current_correct THEN 1.0 WHEN NOT current_correct THEN 0.0 END), 3) AS live_accuracy,
           shadow_model_version, count(shadow_correct) AS shadow_labels,
           round(avg(CASE WHEN shadow_correct THEN 1.0 WHEN NOT shadow_correct THEN 0.0 END), 3) AS shadow_accuracy
    FROM "${local.database}"."app_labels"
    WHERE usable
    GROUP BY 1, 2, 3, 6
    ORDER BY 1, 3 DESC, 2;
  SQL
}

resource "aws_athena_named_query" "label_flow" {
  name        = "app-label-flow"
  description = "Clinician labels per modality and week: how many count toward retraining, and why the rest do not"
  workgroup   = aws_athena_workgroup.ml.id
  database    = aws_glue_catalog_database.ml.name
  query       = <<-SQL
    -- The retrain trigger starts a run at ${var.retrain_threshold} new usable labels per modality.
    SELECT modality, date_trunc('week', labeled_at) AS week, truth_source,
           count(*) AS labels, count_if(usable) AS usable, count_if(usable AND split = 'field_test') AS held_out,
           array_join(array_agg(DISTINCT NULLIF(skip_reason, '')), ', ') AS skip_reasons
    FROM "${local.database}"."app_labels"
    GROUP BY 1, 2, 3
    ORDER BY 2 DESC, 1, 3;
  SQL
}

resource "aws_athena_named_query" "evaluation_history" {
  name        = "pipeline-evaluation-history"
  description = "Every training pipeline evaluation: candidate vs champion, confidence interval, gate"
  workgroup   = aws_athena_workgroup.ml.id
  database    = aws_glue_catalog_database.ml.name
  query       = <<-SQL
    SELECT modality, evaluated_at, execution_id, quick, primary_metric,
           round(candidate_primary, 4) AS candidate, round(champion_primary, 4) AS champion,
           round(diff_ci_low, 4) AS diff_ci_low, round(diff_ci_high, 4) AS diff_ci_high,
           gate_passed, parity_ok, champion_test_overlap_possible, gate_reasons
    FROM "${local.database}"."model_evaluations"
    ORDER BY modality, evaluated_at DESC;
  SQL
}
