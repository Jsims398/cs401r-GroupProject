# ── modules/ml_pipeline ──────────────────────────────────────────────────────
# Model Registry groups the training pipeline registers into (Phase 4.2).
# The pipeline itself (Phase 4.3) is defined in ml/pipeline/, not here.

resource "aws_sagemaker_model_package_group" "this" {
  for_each = toset(var.modalities)

  model_package_group_name        = "${var.project}-${var.environment}-${each.key}"
  model_package_group_description = "DxAI ${each.key} model releases"
  tags                            = { Modality = each.key }
}
