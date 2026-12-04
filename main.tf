locals {
  function_name       = "${var.project_name}-${var.environment}"
  table_name          = "${var.project_name}-${var.environment}-audit"
  schedule_name       = "${var.project_name}-${var.environment}-daily"
  schedule_group_name = "${var.project_name}-${var.environment}"
  log_group_name      = "/aws/lambda/${local.function_name}"
}

data "archive_file" "lambda" {
  type        = "zip"
  source_file = "${path.module}/lambda/handler.py"
  output_path = "${path.module}/.terraform/${local.function_name}.zip"
}

resource "aws_dynamodb_table" "audit" {
  name         = local.table_name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "resource_key"
  range_key    = "event_id"

  attribute {
    name = "resource_key"
    type = "S"
  }

  attribute {
    name = "event_id"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = local.log_group_name
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "janitor" {
  function_name    = local.function_name
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  handler          = "handler.lambda_handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 300
  memory_size      = 256

  environment {
    variables = {
      AUDIT_TABLE_NAME                = aws_dynamodb_table.audit.name
      AUDIT_TTL_DAYS                  = tostring(var.audit_ttl_days)
      DRY_RUN                         = tostring(var.dry_run)
      OPT_OUT_TAG_KEY                 = var.opt_out_tag_key
      OPT_OUT_TAG_VALUE               = var.opt_out_tag_value
      UNATTACHED_VOLUME_MIN_AGE_DAYS  = tostring(var.unattached_volume_min_age_days)
      SNAPSHOT_RETENTION_DAYS         = tostring(var.snapshot_retention_days)
      MONTHLY_EBS_VOLUME_USD_PER_GB   = tostring(var.monthly_ebs_volume_usd_per_gb)
      MONTHLY_EBS_SNAPSHOT_USD_PER_GB = tostring(var.monthly_ebs_snapshot_usd_per_gb)
      MONTHLY_ELASTIC_IP_USD          = tostring(var.monthly_elastic_ip_usd)
      SMTP_SECRET_ARN                 = var.smtp_secret_arn
      SMTP_HOST                       = var.smtp_host
      SMTP_PORT                       = tostring(var.smtp_port)
      SMTP_USE_STARTTLS               = tostring(var.smtp_use_starttls)
      SMTP_FROM                       = var.smtp_from
      SMTP_RECIPIENTS                 = join(",", var.smtp_recipients)
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda]
}

resource "aws_scheduler_schedule_group" "janitor" {
  name = local.schedule_group_name
}

resource "aws_scheduler_schedule" "daily" {
  name                         = local.schedule_name
  group_name                   = aws_scheduler_schedule_group.janitor.name
  description                  = "Daily FinOps Cloud Janitor inventory and cleanup run."
  schedule_expression          = var.schedule_expression
  schedule_expression_timezone = var.schedule_timezone
  state                        = var.schedule_enabled ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.janitor.arn
    role_arn = aws_iam_role.scheduler.arn
  }
}

resource "aws_lambda_permission" "scheduler" {
  statement_id  = "AllowEventBridgeSchedulerInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.janitor.function_name
  principal     = "scheduler.amazonaws.com"
  source_arn    = aws_scheduler_schedule.daily.arn
}