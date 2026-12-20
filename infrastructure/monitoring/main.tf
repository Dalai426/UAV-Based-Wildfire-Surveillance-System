resource "aws_budgets_budget" "account_monthly" {
  name         = "account-monthly-cost-budget"
  budget_type  = "COST"
  limit_amount = "30"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = var.budget_notification_emails
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = var.budget_notification_emails
  }
}

resource "aws_cloudwatch_log_group" "gs_lambda_logs" {
  name              = "/${var.project_name}/gs/logs"
  retention_in_days = 90
}

resource "aws_cloudwatch_log_group" "dashboard_lambda_logs" {
  name              = "/${var.project_name}/dashboard/logs"
  retention_in_days = 90
}

// Cloud Trail
resource "aws_cloudwatch_log_group" "auth_audit" {
  name              = "/aws/cloudtrail/${var.project_name}/auth-audit"
  retention_in_days = 30
}
# CloudTrail IAM role for CloudWatch Logs
data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

data "aws_iam_policy_document" "cloudtrail_s3" {
  statement {
    sid       = "AWSCloudTrailAclCheck"
    effect    = "Allow"
    actions   = ["s3:GetBucketAcl"]
    resources = [var.sys_op_log_bucket_arn]

    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }
  }

  statement {
    sid       = "AWSCloudTrailWrite"
    effect    = "Allow"
    actions   = ["s3:PutObject"]

    resources = [
      "${var.sys_op_log_bucket_arn}/AWSLogs/${data.aws_caller_identity.current.account_id}/*"
    ]

    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "s3:x-amz-acl"
      values   = ["bucket-owner-full-control"]
    }
  }
}

resource "aws_s3_bucket_policy" "cognito_audit_logs" {
  bucket = var.sys_op_log_bucket_id
  policy = data.aws_iam_policy_document.cloudtrail_s3.json
}

resource "aws_cloudtrail" "cognito_audit" {
  name                          = "${var.project_name}-cognito-audit"
  s3_bucket_name                = var.sys_op_log_bucket_id
  include_global_service_events = false
  is_multi_region_trail         = false
  enable_logging                = true
  enable_log_file_validation    = true

  event_selector {
    read_write_type           = "All"
    include_management_events = true
  }

  depends_on = [
    aws_s3_bucket_policy.cognito_audit_logs,
  ]
}

resource "aws_cloudwatch_event_rule" "cognito_audit" {
  name        = "${var.project_name}-cognito-audit"
  description = "Capture Cognito User Pool API events"

  event_pattern = jsonencode({
    source = ["aws.cognito-idp"]

    "detail-type" = [
      "AWS API Call via CloudTrail"
    ]

    detail = {
      eventSource = ["cognito-idp.amazonaws.com"]
    }
  })
}

resource "aws_cloudwatch_log_resource_policy" "auth_audit" {
  policy_name = "${var.project_name}-cognito-audit-policy"

  policy_document = jsonencode({
    Version = "2012-10-17"

    Statement = [{
      Effect = "Allow"

      Principal = {
        Service = "events.amazonaws.com"
      }

      Action = [
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ]

      Resource = "${aws_cloudwatch_log_group.auth_audit.arn}:*"
    }]
  })
}

resource "aws_cloudwatch_event_target" "cognito_audit_logs" {
  rule = aws_cloudwatch_event_rule.cognito_audit.name
  arn  = aws_cloudwatch_log_group.auth_audit.arn
}