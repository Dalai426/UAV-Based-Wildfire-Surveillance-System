variable "budget_notification_emails" {
  description = "People Who Receive Emails When Budget Surpass Limit"
  type        = list(string)
}

variable "project_name" {
  description = "Project Name"
  type        = string
}

variable "sys_op_log_bucket_id" {
  description = "Cloud Trail Bucket ID"
  type        = string
}

variable "sys_op_log_bucket_arn" {
  description = "Cloud Trail Bucket ARN"
  type        = string
}