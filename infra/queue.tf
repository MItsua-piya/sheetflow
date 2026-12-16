locals {
  worker_timeout = 120
}

resource "aws_sqs_queue" "grading" {
  name                      = "${var.project}-grading"
  message_retention_seconds = 86400
  sqs_managed_sse_enabled   = true

  # AWS recommends six times the function timeout. Ordinary failures do not wait
  # this long: the worker shortens the delay itself. Only crashes do.
  visibility_timeout_seconds = local.worker_timeout * 6

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dead_letters.arn
    maxReceiveCount     = var.max_attempts
  })
}

resource "aws_sqs_queue" "dead_letters" {
  name                       = "${var.project}-dead-letters"
  message_retention_seconds  = 1209600
  visibility_timeout_seconds = 180
  sqs_managed_sse_enabled    = true
}

resource "aws_sqs_queue_policy" "grading" {
  queue_url = aws_sqs_queue.grading.id
  policy    = data.aws_iam_policy_document.s3_to_queue.json
}

data "aws_iam_policy_document" "s3_to_queue" {
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.grading.arn]

    principals {
      type        = "Service"
      identifiers = ["s3.amazonaws.com"]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_s3_bucket.uploads.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_s3_bucket_notification" "uploads" {
  bucket = aws_s3_bucket.uploads.id

  queue {
    queue_arn     = aws_sqs_queue.grading.arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "uploads/"
  }

  # S3 checks that it may write to the queue when this is created.
  depends_on = [aws_sqs_queue_policy.grading]
}
