output "bucket_name" {
  description = "Name of the bucket"
  value       = aws_s3_bucket.this.id
}

output "bucket_arn" {
  description = "ARN of the bucket — passed to iam for prefix-scoped grants"
  value       = aws_s3_bucket.this.arn
}
