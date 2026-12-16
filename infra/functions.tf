locals {
  parameter_prefix = "/${var.project}"
  parameter_arn    = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter${local.parameter_prefix}"

  # Every function gets its own role with only the permissions listed here.
  functions = {
    api = {
      handler = "api.handler"
      timeout = 15
      memory  = 512
      environment = {
        TABLE_NAME          = aws_dynamodb_table.sheets.name
        UPLOAD_BUCKET       = aws_s3_bucket.uploads.bucket
        QUEUE_URL           = aws_sqs_queue.grading.url
        API_TOKEN_PARAMETER = "${local.parameter_prefix}/api-token"
      }
      permissions = [
        {
          actions = [
            "dynamodb:BatchWriteItem",
            "dynamodb:GetItem",
            "dynamodb:Query",
            "dynamodb:UpdateItem",
          ]
          resources = [aws_dynamodb_table.sheets.arn]
        },
        {
          # A presigned link can do only what the role that signed it can do.
          actions   = ["s3:PutObject", "s3:GetObject"]
          resources = ["${aws_s3_bucket.uploads.arn}/uploads/*"]
        },
        {
          actions   = ["sqs:SendMessage"]
          resources = [aws_sqs_queue.grading.arn]
        },
        {
          actions   = ["ssm:GetParameter"]
          resources = ["${local.parameter_arn}/api-token"]
        },
      ]
    }

    worker = {
      handler = "worker.handler"
      timeout = local.worker_timeout
      memory  = 512
      environment = {
        TABLE_NAME               = aws_dynamodb_table.sheets.name
        UPLOAD_BUCKET            = aws_s3_bucket.uploads.bucket
        QUEUE_URL                = aws_sqs_queue.grading.url
        MAX_ATTEMPTS             = tostring(var.max_attempts)
        LEASE_SECONDS            = tostring(local.worker_timeout + 10) # outlives the function
        GRADER                   = var.grader
        GEMINI_MODEL             = var.gemini_model
        GEMINI_API_KEY_PARAMETER = "${local.parameter_prefix}/gemini-api-key"
        MOCK_SECONDS             = var.mock_seconds
      }
      permissions = [
        {
          actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
          resources = [aws_dynamodb_table.sheets.arn]
        },
        {
          actions   = ["s3:GetObject"]
          resources = ["${aws_s3_bucket.uploads.arn}/uploads/*"]
        },
        {
          actions = [
            "sqs:ChangeMessageVisibility",
            "sqs:DeleteMessage",
            "sqs:GetQueueAttributes",
            "sqs:ReceiveMessage",
          ]
          resources = [aws_sqs_queue.grading.arn]
        },
        {
          actions   = ["ssm:GetParameter"]
          resources = ["${local.parameter_arn}/gemini-api-key"]
        },
      ]
    }

    dead-letter = {
      handler = "dead_letter.handler"
      timeout = 30
      memory  = 256
      environment = {
        TABLE_NAME = aws_dynamodb_table.sheets.name
      }
      permissions = [
        {
          actions   = ["dynamodb:UpdateItem"]
          resources = [aws_dynamodb_table.sheets.arn]
        },
        {
          actions   = ["sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ReceiveMessage"]
          resources = [aws_sqs_queue.dead_letters.arn]
        },
      ]
    }
  }
}

# boto3 ships with the Lambda runtime, so there is nothing to install or build.
data "archive_file" "backend" {
  type        = "zip"
  source_dir  = "${path.module}/../backend"
  output_path = "${path.module}/build/backend.zip"
  excludes    = ["__pycache__", "__pycache__/**"]
}

resource "aws_lambda_function" "this" {
  for_each = local.functions

  function_name    = "${var.project}-${each.key}"
  role             = aws_iam_role.function[each.key].arn
  filename         = data.archive_file.backend.output_path
  source_code_hash = data.archive_file.backend.output_base64sha256
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = each.value.handler
  timeout          = each.value.timeout
  memory_size      = each.value.memory

  environment {
    variables = merge(each.value.environment, { ENVIRONMENT = var.project })
  }

  # The log group must exist first, or Lambda creates one that never expires.
  depends_on = [aws_cloudwatch_log_group.function, aws_iam_role_policy.function]
}

resource "aws_cloudwatch_log_group" "function" {
  for_each = local.functions

  name              = "/aws/lambda/${var.project}-${each.key}"
  retention_in_days = 14
}

resource "aws_iam_role" "function" {
  for_each = local.functions

  name               = "${var.project}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "function" {
  for_each = local.functions

  name   = "permissions"
  role   = aws_iam_role.function[each.key].id
  policy = data.aws_iam_policy_document.function[each.key].json
}

data "aws_iam_policy_document" "function" {
  for_each = local.functions

  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.function[each.key].arn}:*"]
  }

  dynamic "statement" {
    for_each = each.value.permissions

    content {
      actions   = statement.value.actions
      resources = statement.value.resources
    }
  }
}

resource "aws_lambda_event_source_mapping" "grading" {
  event_source_arn        = aws_sqs_queue.grading.arn
  function_name           = aws_lambda_function.this["worker"].arn
  batch_size              = 1 # one slow sheet never holds up another
  function_response_types = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = var.max_concurrency
  }
}

resource "aws_lambda_event_source_mapping" "dead_letters" {
  event_source_arn = aws_sqs_queue.dead_letters.arn
  function_name    = aws_lambda_function.this["dead-letter"].arn
  batch_size       = 10
}
