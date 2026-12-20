# The Role for Lambda Functions.
resource "aws_iam_role" "lambda_role" {
  for_each = var.permissions_for_lambda
  name     = "${var.project_name}-${each.key}-lambda-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "lambda.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      }
    ]
  })
}

# The Lambda Role's Policy for VPC Access.
resource "aws_iam_policy" "lambda_vpc_access" {
  name        = "${var.project_name}-lambda-vpc-access"
  description = "Allow Lambda to manage network interfaces for VPC access"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "ec2:CreateNetworkInterface",
        "ec2:DescribeNetworkInterfaces",
        "ec2:DeleteNetworkInterface",
        "ec2:AssignPrivateIpAddresses",
        "ec2:UnassignPrivateIpAddresses"
      ]
      Resource = "*" # Required by AWS — EC2 network interfaces have no ARN scope
    }]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_vpc_access" {
  for_each   = var.permissions_for_lambda
  role       = aws_iam_role.lambda_role[each.key].name
  policy_arn = aws_iam_policy.lambda_vpc_access.arn
}

# The Lambda Role's Policy for Logging.
resource "aws_iam_policy" "lambda_logging" {
  for_each    = var.permissions_for_lambda
  name        = "${var.project_name}-${each.key}-lambda-logging"
  description = "Allow Lambda functions to write to the shared log group"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ]
      Resource = "${each.value.log_group_arn}:*"
    }]
  })
}
resource "aws_iam_role_policy_attachment" "lambda_logging" {
  for_each   = var.permissions_for_lambda
  role       = aws_iam_role.lambda_role[each.key].name
  policy_arn = aws_iam_policy.lambda_logging[each.key].arn
}

# Attaching SNS policy to Lambda role
resource "aws_iam_role_policy_attachment" "lambda_sns_publish" {
  for_each   = var.permissions_for_lambda
  role       = aws_iam_role.lambda_role[each.key].name
  policy_arn = var.sns_policy_arn
}

# The Role for reading users from cognito
resource "aws_iam_policy" "lambda_cognito_read" {
  name = "${var.project_name}-lambda-cognito-read"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "cognito-idp:AdminGetUser",
          "cognito-idp:ListUsers",
          "cognito-idp:AdminUpdateUserAttributes"
        ]
        Resource = "arn:aws:cognito-idp:eu-north-1:876875539928:userpool/eu-north-1_yiBrC3S2O"
      }
    ]
  })
}
resource "aws_iam_role_policy_attachment" "read_from_cognito" {
  role       = aws_iam_role.lambda_role["dashboardBackend"].name
  policy_arn = aws_iam_policy.lambda_cognito_read.arn
}

# The Role for Pre-signing S3 URLs
resource "aws_iam_role_policy" "lambda_s3_presign" {
  name = "${var.project_name}-s3-pre-sign-read"
  role = aws_iam_role.lambda_role["dashboardBackend"].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:ListBucket"
        ]
        Resource = var.s3_bucket_arn
      },
      {
        Effect = "Allow"
        Action = [
          "s3:PutObject",
          "s3:GetObject",
          "s3:DeleteObject"
        ]
        Resource = "${var.s3_bucket_arn}/*"
      }
    ]
  })
}

# The Lambda Role's Policy for Basic Execution.
resource "aws_iam_role_policy_attachment" "lambda_basic_execution" {
  for_each   = var.permissions_for_lambda
  role       = aws_iam_role.lambda_role[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# The Role for API Gateway to write logs to CloudWatch
resource "aws_iam_role" "api_gateway_cloudwatch" {
  name = "${var.project_name}-api-gateway-cloudwatch-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Principal = {
        Service = "apigateway.amazonaws.com"
      }
      Action = "sts:AssumeRole"
    }]
  })
}
resource "aws_iam_role_policy_attachment" "api_gateway_logging" {
  role       = aws_iam_role.api_gateway_cloudwatch.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
}
resource "aws_api_gateway_account" "main" {
  cloudwatch_role_arn = aws_iam_role.api_gateway_cloudwatch.arn

  depends_on = [
    aws_iam_role_policy_attachment.api_gateway_logging
  ]
}

# The Role for IoT Core
resource "aws_iam_role" "iot_core_role" {
  #https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/iam_role
  name = "${var.project_name}-IoT-credentials-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "credentials.iot.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      }
    ]
  })
}

resource "aws_iam_role_policy" "iot_s3_access" {
  name = "${var.project_name}-iot-s3-access"
  role = aws_iam_role.iot_core_role.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:PutObject",
          "s3:GetObject"
        ]
        Resource = "${var.s3_bucket_arn}/*"
      },
      {
        Effect = "Allow"
        Action = [
          "s3:ListBucket"
        ]
        Resource = var.s3_bucket_arn
      },
      {
        Effect = "Allow"
        Action = [
          "execute-api:Invoke"
        ]
        Resource = "${var.gs_backend_api_execution_arn}/*"
      }
    ]
  })
}

resource "aws_iot_role_alias" "iot_core_role_alias" {
  alias               = "GSRoleAlias"
  role_arn            = aws_iam_role.iot_core_role.arn
  credential_duration = 3600
}

# Create the IoT Policy allowing devices to assume the above Role Alias
resource "aws_iot_policy" "iot_credential_policy" {
  name = "${var.project_name}-IoT-credential-policy"

  # It controls what an IoT device/certificate can do (connect, publish, subscribe)

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "iot:AssumeRoleWithCertificate"
        Resource = aws_iot_role_alias.iot_core_role_alias.arn
      }
    ]
  })
}

data "aws_iot_endpoint" "credential_provider" {
  endpoint_type = "iot:CredentialProvider"
}

# Policy allowing the ground station role to write logs to CloudWatch.
resource "aws_iam_policy" "ground_station_cloudwatch" {
  name = "${var.project_name}-ground-station-cloudwatch"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "logs:DescribeLogGroups",
        "logs:DescribeLogStreams",
        "logs:PutRetentionPolicy"
      ]
      Resource = "*"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ground_station_cloudwatch" {
  role       = aws_iam_role.iot_core_role.name
  policy_arn = aws_iam_policy.ground_station_cloudwatch.arn
}

# Dedicated IAM Role for the AWS IoT Core service to write logs
data "aws_caller_identity" "current" {}
resource "aws_iam_role" "iot_service_logging" {
  name = "drone-surveillance-system-iot-service-logging"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action = "sts:AssumeRole"
      Effect = "Allow"
      Principal = { Service = "iot.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
      }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "iot_service_logging" {
  role       = aws_iam_role.iot_service_logging.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSIoTLogging"
}

resource "aws_iot_logging_options" "main" {
  default_log_level = "INFO" # Logs both successful AssumeRoleWithCertificate (INFO) and failed cert/policy checks (ERROR)
  role_arn          = aws_iam_role.iot_service_logging.arn

  depends_on = [aws_iam_role_policy_attachment.iot_service_logging]
}