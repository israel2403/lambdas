locals {
  functions = {
    send-push     = { dir = "send_push", timeout = 30, memory = 128 }
    export-corpus = { dir = "export_corpus", timeout = 900, memory = 512 }
    admin-summary = { dir = "admin_summary", timeout = 120, memory = 128 }
  }
  service_env = {
    IDENTITY_API     = var.identity_api
    SERVICE_EMAIL    = var.service_email
    SERVICE_PASSWORD = var.service_password
  }
  function_env = {
    export-corpus = merge(local.service_env, {
      S3_ENDPOINT    = var.s3_endpoint
      S3_ACCESS_KEY  = var.s3_access_key
      S3_SECRET_KEY  = var.s3_secret_key
      CORPUS_API     = var.corpus_api
      TZ_NAME        = var.time_zone
    })
    admin-summary = merge(local.service_env, {
      GOALS_API          = var.goals_api
      SES_ENDPOINT       = var.ses_endpoint
      SUMMARY_SENDER     = var.summary_sender
      SUMMARY_RECIPIENTS = var.summary_recipients
    })
    send-push = {
      FCM_PROJECT_ID  = var.fcm_project_id
      FCM_CREDENTIALS = var.fcm_credentials
    }
  }
}

# --- Delivery queue for notification-service (phase 5b push), with a dead-letter queue.
resource "aws_sqs_queue" "delivery_dlq" {
  name                      = "notifications-delivery-dlq"
  message_retention_seconds = 1209600
}

resource "aws_sqs_queue" "delivery" {
  name                       = "notifications-delivery"
  visibility_timeout_seconds = 180 # >= 6 x send-push timeout
  message_retention_seconds  = 345600
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.delivery_dlq.arn
    maxReceiveCount     = 5
  })
}

# --- One execution role for the three functions (LocalStack does not enforce IAM; real AWS would).
data "aws_iam_policy_document" "assume_lambda" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "nahuatl-lambdas"
  assume_role_policy = data.aws_iam_policy_document.assume_lambda.json
}

data "aws_iam_policy_document" "lambda" {
  statement {
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["*"]
  }
  statement {
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.delivery.arn]
  }
  statement {
    actions   = ["ses:SendEmail", "ses:SendRawEmail"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "lambda" {
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

# --- Functions (code in ../functions/<dir>/handler.py).
data "archive_file" "function" {
  for_each    = local.functions
  type        = "zip"
  output_path = "${path.module}/build/${each.key}.zip"
  source {
    filename = "handler.py"
    content  = file("${path.module}/../functions/${each.value.dir}/handler.py")
  }
  dynamic "source" {
    for_each = fileset("${path.module}/../functions/common", "*.py")
    content {
      filename = "common/${source.value}"
      content  = file("${path.module}/../functions/common/${source.value}")
    }
  }
}

resource "aws_cloudwatch_log_group" "function" {
  for_each          = local.functions
  name              = "/aws/lambda/${each.key}"
  retention_in_days = 14
}

resource "aws_lambda_function" "function" {
  for_each         = local.functions
  function_name    = each.key
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.13"
  handler          = "handler.handler"
  filename         = data.archive_file.function[each.key].output_path
  source_code_hash = data.archive_file.function[each.key].output_base64sha256
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  environment { variables = local.function_env[each.key] }
  depends_on = [aws_cloudwatch_log_group.function, aws_iam_role_policy.lambda]
}

resource "aws_lambda_event_source_mapping" "delivery" {
  event_source_arn        = aws_sqs_queue.delivery.arn
  function_name           = aws_lambda_function.function["send-push"].arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]
}

# --- Schedules (EventBridge Scheduler, local time).
resource "aws_iam_role" "scheduler" {
  name = "nahuatl-scheduler"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "scheduler.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = [for name in ["export-corpus", "admin-summary"] : aws_lambda_function.function[name].arn]
    }]
  })
}

locals {
  schedules = {
    export-corpus-nightly = { function = "export-corpus", cron = "cron(0 2 * * ? *)" }
    admin-summary-daily   = { function = "admin-summary", cron = "cron(0 8 * * ? *)" }
  }
}

resource "aws_scheduler_schedule" "schedule" {
  for_each                     = local.schedules
  name                         = each.key
  schedule_expression          = each.value.cron
  schedule_expression_timezone = var.time_zone
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_lambda_function.function[each.value.function].arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ source = "aws.scheduler", schedule = each.key })
  }
}

# --- SES identity for the admin summary.
resource "aws_ses_email_identity" "summary" {
  email = var.summary_sender
}
