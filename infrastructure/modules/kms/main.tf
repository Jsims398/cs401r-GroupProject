# ── modules/kms ──────────────────────────────────────────────────────────────
# One customer-managed key encrypts both S3 buckets (health-style data).
#
# No explicit key policy: AWS's default policy delegates to IAM, so access is
# granted per role in modules/iam (kms:Decrypt / GenerateDataKey on this ARN).

resource "aws_kms_key" "this" {
  description             = "${var.project}-${var.environment} data and model artifact encryption"
  enable_key_rotation     = true
  deletion_window_in_days = var.deletion_window_in_days
  tags                    = { Name = "${var.project}-${var.environment}-kms" }
}

resource "aws_kms_alias" "this" {
  name          = "alias/${var.project}-${var.environment}"
  target_key_id = aws_kms_key.this.key_id
}
