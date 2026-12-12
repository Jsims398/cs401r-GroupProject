# Read-only IAM role that Grafana Cloud's CloudWatch data source assumes ("Grafana Assume Role").
# Created only when grafana_external_id is set. The external ID is not a secret; the
# sts:ExternalId condition is what stops other Grafana customers from assuming the role.

resource "aws_iam_role" "grafana_cloudwatch" {
  count = var.grafana_external_id == "" ? 0 : 1
  name  = "${local.prefix}-grafana-cloudwatch"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = "arn:aws:iam::${var.grafana_aws_account_id}:root" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "sts:ExternalId" = var.grafana_external_id } }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "grafana_cloudwatch_read" {
  count      = length(aws_iam_role.grafana_cloudwatch)
  role       = aws_iam_role.grafana_cloudwatch[0].name
  policy_arn = "arn:aws:iam::aws:policy/CloudWatchReadOnlyAccess"
}

# Extra calls the Grafana CloudWatch data source uses for region and resource-tag lookups.
locals {
  grafana_lookup_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["tag:GetResources", "ec2:DescribeRegions", "ec2:DescribeInstances"]
      Resource = "*"
    }]
  })
}

resource "aws_iam_role_policy" "grafana_cloudwatch_lookup" {
  count  = length(aws_iam_role.grafana_cloudwatch)
  name   = "grafana-lookups"
  role   = aws_iam_role.grafana_cloudwatch[0].id
  policy = local.grafana_lookup_policy
}

# Fallback when Grafana Assume Role is refused: a read-only IAM user whose access key is pasted
# into the data source ("Access & secret key"). The key is created by hand in the IAM console,
# never in Terraform, so the secret stays out of state, tfvars and git.
resource "aws_iam_user" "grafana_reader" {
  count = var.grafana_reader_user ? 1 : 0
  name  = "${local.prefix}-grafana-reader"
}

resource "aws_iam_user_policy_attachment" "grafana_reader_read" {
  count      = length(aws_iam_user.grafana_reader)
  user       = aws_iam_user.grafana_reader[0].name
  policy_arn = "arn:aws:iam::aws:policy/CloudWatchReadOnlyAccess"
}

resource "aws_iam_user_policy" "grafana_reader_lookup" {
  count  = length(aws_iam_user.grafana_reader)
  name   = "grafana-lookups"
  user   = aws_iam_user.grafana_reader[0].name
  policy = local.grafana_lookup_policy
}
