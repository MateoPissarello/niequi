data "aws_caller_identity" "current" {}

locals {
  name_prefix = "${var.project_name}-${var.environment}"
  account_id  = data.aws_caller_identity.current.account_id
}

# ==================== AUDIT S3 BUCKET (FRAUD EVIDENCE + CLOUDTRAIL) ====================
resource "aws_s3_bucket" "audit" {
  bucket        = "${local.name_prefix}-audit-${local.account_id}"
  force_destroy = true

  tags = {
    Name = "${local.name_prefix}-audit"
  }
}

resource "aws_s3_bucket_public_access_block" "audit" {
  bucket                  = aws_s3_bucket.audit.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "audit" {
  bucket = aws_s3_bucket.audit.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "audit" {
  bucket = aws_s3_bucket.audit.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "audit_bucket_policy" {
  statement {
    sid     = "AWSCloudTrailAclCheck"
    actions = ["s3:GetBucketAcl"]
    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }
    resources = [aws_s3_bucket.audit.arn]
  }

  statement {
    sid     = "AWSCloudTrailWrite"
    actions = ["s3:PutObject"]
    principals {
      type        = "Service"
      identifiers = ["cloudtrail.amazonaws.com"]
    }
    resources = ["${aws_s3_bucket.audit.arn}/cloudtrail/AWSLogs/${local.account_id}/*"]
    condition {
      test     = "StringEquals"
      variable = "s3:x-amz-acl"
      values   = ["bucket-owner-full-control"]
    }
  }
}

resource "aws_s3_bucket_policy" "audit" {
  bucket = aws_s3_bucket.audit.id
  policy = data.aws_iam_policy_document.audit_bucket_policy.json
}

# ==================== AWS CLOUDTRAIL (INTEGRITY VALIDATION) ====================
resource "aws_cloudtrail" "this" {
  name                          = "${local.name_prefix}-trail"
  s3_bucket_name                = aws_s3_bucket.audit.id
  s3_key_prefix                 = "cloudtrail"
  include_global_service_events = true
  is_multi_region_trail         = false
  enable_log_file_validation    = true

  depends_on = [aws_s3_bucket_policy.audit]

  tags = {
    Name = "${local.name_prefix}-trail"
  }
}

# ==================== ASYNC FRAUD PIPELINE (STREAMS -> LAMBDA -> SNS/S3/DLQ) ====================
resource "aws_sns_topic" "fraud_alerts" {
  name = "${local.name_prefix}-fraud-alerts"

  tags = {
    Name = "${local.name_prefix}-fraud-alerts"
  }
}

resource "aws_sqs_queue" "fraud_dlq" {
  name                      = "${local.name_prefix}-fraud-dlq"
  message_retention_seconds = 1209600 # 14 days
  sqs_managed_sse_enabled   = true

  tags = {
    Name = "${local.name_prefix}-fraud-dlq"
  }
}

data "archive_file" "fraud_lambda" {
  type        = "zip"
  source_file = var.lambda_source_file
  output_path = "${path.module}/fraud_processor.zip"
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fraud_lambda" {
  name               = "${local.name_prefix}-fraud-lambda-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_iam_policy_document" "fraud_lambda" {
  statement {
    sid = "Logs"
    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = ["arn:aws:logs:${var.aws_region}:${local.account_id}:log-group:/aws/lambda/${local.name_prefix}-fraud-processor:*"]
  }

  statement {
    sid = "DynamoDBStreamRead"
    actions = [
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
      "dynamodb:DescribeStream",
      "dynamodb:ListStreams",
    ]
    resources = [var.transactions_stream_arn]
  }

  statement {
    sid       = "PublishFraudSNS"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.fraud_alerts.arn]
  }

  statement {
    sid       = "ArchiveFraudEvidenceS3"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.audit.arn}/fraud-events/*"]
  }

  statement {
    sid       = "SendFailedToDLQ"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.fraud_dlq.arn]
  }
}

resource "aws_iam_role_policy" "fraud_lambda" {
  name   = "${local.name_prefix}-fraud-lambda-policy"
  role   = aws_iam_role.fraud_lambda.id
  policy = data.aws_iam_policy_document.fraud_lambda.json
}

resource "aws_cloudwatch_log_group" "fraud_lambda" {
  name              = "/aws/lambda/${local.name_prefix}-fraud-processor"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "fraud_processor" {
  function_name    = "${local.name_prefix}-fraud-processor"
  role             = aws_iam_role.fraud_lambda.arn
  handler          = "fraud_processor.handler"
  runtime          = "python3.12"
  filename         = data.archive_file.fraud_lambda.output_path
  source_code_hash = data.archive_file.fraud_lambda.output_base64sha256
  timeout          = 15
  memory_size      = 128

  environment {
    variables = {
      FRAUD_SNS_TOPIC_ARN = aws_sns_topic.fraud_alerts.arn
      AUDIT_S3_BUCKET     = aws_s3_bucket.audit.id
    }
  }

  depends_on = [aws_cloudwatch_log_group.fraud_lambda]

  tags = {
    Name = "${local.name_prefix}-fraud-processor"
  }
}

resource "aws_lambda_event_source_mapping" "fraud_stream" {
  event_source_arn               = var.transactions_stream_arn
  function_name                  = aws_lambda_function.fraud_processor.arn
  starting_position              = "LATEST"
  batch_size                     = 10
  maximum_retry_attempts         = 2
  bisect_batch_on_function_error = true

  filter_criteria {
    filter {
      pattern = jsonencode({
        eventName = ["INSERT"]
        dynamodb = {
          NewImage = {
            status = {
              S = ["REJECTED_FRAUD"]
            }
          }
        }
      })
    }
  }

  destination_config {
    on_failure {
      destination_arn = aws_sqs_queue.fraud_dlq.arn
    }
  }
}

# ==================== CLOUDWATCH METRIC FILTER, ALARMS & DASHBOARD ====================
resource "aws_cloudwatch_log_metric_filter" "fraud_rejections" {
  name           = "${local.name_prefix}-fraud-rejections"
  pattern        = "{ $.message = \"fraud_rule_triggered\" }"
  log_group_name = var.backend_log_group_name

  metric_transformation {
    name      = "FraudRejections"
    namespace = "Nequi/${var.environment}"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  alarm_name          = "${local.name_prefix}-alb-5xx"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "HTTPCode_Target_5XX_Count"
  namespace           = "AWS/ApplicationELB"
  period              = 60
  statistic           = "Sum"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_description   = "Alert when Nequi backend returns any 5xx error"
  alarm_actions       = [aws_sns_topic.fraud_alerts.arn]

  dimensions = {
    LoadBalancer = var.alb_arn_suffix
  }
}

resource "aws_cloudwatch_metric_alarm" "fraud_dlq" {
  alarm_name          = "${local.name_prefix}-fraud-dlq-not-empty"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "ApproximateNumberOfMessagesVisible"
  namespace           = "AWS/SQS"
  period              = 60
  statistic           = "Maximum"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_description   = "Alert when failed fraud events reach the SQS DLQ"
  alarm_actions       = [aws_sns_topic.fraud_alerts.arn]

  dimensions = {
    QueueName = aws_sqs_queue.fraud_dlq.name
  }
}

resource "aws_cloudwatch_metric_alarm" "fraud_spike" {
  alarm_name          = "${local.name_prefix}-fraud-spike"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 1
  metric_name         = "FraudRejections"
  namespace           = "Nequi/${var.environment}"
  period              = 300
  statistic           = "Sum"
  threshold           = 5
  treat_missing_data  = "notBreaching"
  alarm_description   = "Alert on spike of fraud rule rejections (>= 5 in 5m)"
  alarm_actions       = [aws_sns_topic.fraud_alerts.arn]
}

resource "aws_cloudwatch_dashboard" "nequi" {
  dashboard_name = "${local.name_prefix}-operations"

  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "metric"
        x      = 0
        y      = 0
        width  = 12
        height = 6
        properties = {
          title  = "ALB Requests & 5XX Errors"
          region = var.aws_region
          metrics = [
            ["AWS/ApplicationELB", "RequestCount", "LoadBalancer", var.alb_arn_suffix],
            [".", "HTTPCode_Target_5XX_Count", ".", "."]
          ]
          period = 60
          stat   = "Sum"
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 0
        width  = 12
        height = 6
        properties = {
          title  = "ECS Fargate CPU & Memory Utilization"
          region = var.aws_region
          metrics = [
            ["AWS/ECS", "CPUUtilization", "ClusterName", var.ecs_cluster_name, "ServiceName", var.ecs_service_name],
            [".", "MemoryUtilization", ".", ".", ".", "."]
          ]
          period = 60
          stat   = "Average"
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 6
        width  = 12
        height = 6
        properties = {
          title  = "Fraud Rejections & SQS DLQ"
          region = var.aws_region
          metrics = [
            ["Nequi/${var.environment}", "FraudRejections"],
            ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.fraud_dlq.name]
          ]
          period = 60
          stat   = "Sum"
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 6
        width  = 12
        height = 6
        properties = {
          title  = "DynamoDB Wallets Latency"
          region = var.aws_region
          metrics = [
            ["AWS/DynamoDB", "SuccessfulRequestLatency", "TableName", var.wallets_table_name, "Operation", "TransactWriteItems"]
          ]
          period = 60
          stat   = "Average"
        }
      }
    ]
  })
}

# ==================== AWS BUDGET (COST CONTROL) ====================
resource "aws_budgets_budget" "monthly" {
  name         = "${local.name_prefix}-monthly-budget"
  budget_type  = "COST"
  limit_amount = var.budget_limit_usd
  limit_unit   = "USD"
  time_unit    = "MONTHLY"
}
