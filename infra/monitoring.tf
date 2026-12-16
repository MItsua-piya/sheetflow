resource "aws_sns_topic" "alerts" {
  count = var.alert_email == "" ? 0 : 1
  name  = "${var.project}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts[0].arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_cloudwatch_metric_alarm" "sheet_failed" {
  alarm_name          = "${var.project}-sheet-failed"
  alarm_description   = "A sheet could not be graded. Open the batch to see why, then retry it."
  namespace           = "SheetFlow"
  metric_name         = "SheetsFailed"
  dimensions          = { Environment = var.project }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = aws_sns_topic.alerts[*].arn
}

resource "aws_cloudwatch_metric_alarm" "queue_stuck" {
  alarm_name          = "${var.project}-queue-stuck"
  alarm_description   = "A sheet has waited over 30 minutes. Check the worker and your Gemini rate limit."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.grading.name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 1800
  treat_missing_data  = "notBreaching"
  alarm_actions       = aws_sns_topic.alerts[*].arn
}

resource "aws_budgets_budget" "monthly" {
  count        = var.alert_email == "" ? 0 : 1
  name         = "${var.project}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    notification_type          = "ACTUAL"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    notification_type          = "FORECASTED"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.alert_email]
  }
}

locals {
  charts = [
    {
      title = "Sheets per minute"
      stat  = "Sum"
      metrics = [
        ["SheetFlow", "SheetsGraded", "Environment", var.project],
        ["SheetFlow", "SheetRetries", "Environment", var.project],
        ["SheetFlow", "SheetsFailed", "Environment", var.project],
      ]
    },
    {
      title = "Seconds to grade one sheet"
      stat  = "p50"
      metrics = [
        ["SheetFlow", "GradingSeconds", "Environment", var.project, { label = "median" }],
        ["SheetFlow", "GradingSeconds", "Environment", var.project, { label = "p95", stat = "p95" }],
      ]
    },
    {
      title = "Sheets in the queue"
      stat  = "Maximum"
      metrics = [
        ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.grading.name, { label = "waiting" }],
        ["AWS/SQS", "ApproximateNumberOfMessagesNotVisible", "QueueName", aws_sqs_queue.grading.name, { label = "being graded or backing off" }],
      ]
    },
    {
      title = "Workers running"
      stat  = "Maximum"
      metrics = [
        ["AWS/Lambda", "ConcurrentExecutions", "FunctionName", aws_lambda_function.this["worker"].function_name],
      ]
    },
  ]
}

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = var.project

  dashboard_body = jsonencode({
    widgets = [
      for index, chart in local.charts : {
        type   = "metric"
        x      = (index % 2) * 12
        y      = floor(index / 2) * 6
        width  = 12
        height = 6
        properties = {
          title   = chart.title
          region  = var.region
          period  = 60
          stat    = chart.stat
          metrics = chart.metrics
        }
      }
    ]
  })
}
