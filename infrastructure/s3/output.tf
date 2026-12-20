output "bucket_arn" {
  description = "ARN of the S3 bucket."
  value       = aws_s3_bucket.s3_bucket.arn
}

output "bucket_id" {
  description = "ID of the S3 bucket."
  value       = aws_s3_bucket.s3_bucket.id
}

output "sys_op_bucket_arn" {
  description = "ARN of the S3 bucket for the System Operation Logs"
  value       = aws_s3_bucket.system_operation_logs.arn
}

output "sys_op_bucket_id" {
  description = "ID of the S3 bucket for the System Operation Logs"
  value       = aws_s3_bucket.system_operation_logs.id
}